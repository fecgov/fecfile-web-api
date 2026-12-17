from fecfiler.transactions.schedule_a.models import ScheduleA
from fecfiler.transactions.schedule_b.models import ScheduleB
from fecfiler.transactions.models import Transaction
from django.db.models import Value, Case, When, Q, Subquery, OuterRef, Exists
import structlog

logger = structlog.get_logger(__name__)


def update_dependent_children(transaction: Transaction):
    """Joint Fundraising Transfer committee names must be updated
    in the contribution_purpose_descrip field of dependent transactions."""
    if transaction.transaction_type_identifier in JF_TRANSFER_DEPENDENCIES:
        dependencies = JF_TRANSFER_DEPENDENCIES[transaction.transaction_type_identifier]

        """Identify the transaction types to update"""
        children = dependencies["children"]
        grandchildren = dependencies["grandchildren"]

        """Establish the queryset with all dependent transactions"""
        dependents = ScheduleA.objects.filter(
            Q(
                transaction__parent_transaction_id=transaction.id,
                transaction__transaction_type_identifier__in=children,
            )
            | Q(
                transaction__parent_transaction__parent_transaction_id=transaction.id,
                transaction__transaction_type_identifier__in=grandchildren,
            )
        )

        """Update the contribution_purpose_descrip field for all dependent transactions.
        Django does not support Case(When()) where the condition using
        joined tables (transaction__). So we use a Subquery to define
        the new description

        Ref: https://code.djangoproject.com/ticket/14104"""
        count = dependents.update(
            contribution_purpose_descrip=Subquery(
                ScheduleA.objects.filter(id=OuterRef("id"))
                .annotate(
                    new_description=get_new_description_clause(
                        dependencies["prefix"], transaction.contact_1.name, transaction.id
                    )
                )
                .values("new_description")[:1]
            ),
        )
        logger.debug(f"Updated {count} dependent transactions for {transaction}")


def update_dependent_parent_purpose_description_if_needed(transaction: Transaction):
    """Update the contribution_purpose_descrip field for PARTNERSHIP_MEMO transactions
    when thier children are created or deleted."""

    if transaction.transaction_type_identifier in PARTNERSHIP_ATTRIBUTIONS:
        update_parent_purpose_description_for_partnership_attributions(
            transaction.parent_transaction
        )
    elif transaction.transaction_type_identifier in (
        CREDIT_CARD_PAYMENT_MEMOS + STAFF_REIMBURSEMENT_MEMOS + PAYMENT_TO_PAYROLL_MEMOS
    ):
        update_parent_purpose_description_for_credit_card_reimbursement_payroll_memos(
            transaction
        )
    elif transaction.parent_transaction:
        update_parent_purpose_description_for_candidate_in_kind_out(transaction)


def update_parent_purpose_description_for_partnership_attributions(parent: Transaction):
    """Update the contribution_purpose_descrip field for PARTNERSHIP_MEMO transactions
    when thier children are created or deleted."""

    if parent:
        if parent.transaction_type_identifier == "PARTNERSHIP_AC_TRANSFER_MEMO":
            partnership_no_children_update = (
                "Partnership attributions do not meet itemization threshold"
            )
            partnership_with_children_update = "See Partnership Attribution(s) below"
        else:
            grandparent = parent.parent_transaction or {
                "transaction_type_identifier": None
            }
            grandparent_dependencies = JF_TRANSFER_DEPENDENCIES.get(
                getattr(grandparent, "transaction_type_identifier", None), {}
            )
            prefix = grandparent_dependencies.get("prefix", "")
            committee_name = getattr(getattr(grandparent, "contact_1", None), "name", "")

            _, _, partnership_no_children_update, partnership_with_children_update = (
                get_jf_transfer_descriptions(prefix, committee_name)
            )
        ScheduleA.objects.filter(transaction__id=parent.id).update(
            contribution_purpose_descrip=Subquery(
                ScheduleA.objects.filter(id=OuterRef("id"))
                .annotate(
                    new_description=Case(
                        When(HAS_CHILDREN, then=Value(partnership_with_children_update)),
                        default=Value(partnership_no_children_update),
                    )
                )
                .values("new_description")[:1]
            )
        )


def update_parent_purpose_description_for_credit_card_reimbursement_payroll_memos(
    transaction: Transaction,
):
    parent = transaction.parent_transaction
    if parent:
        children = parent.children.all()
        has_itemized_children = (
            children.exists() and children.filter(itemized=True).exists()
        )
        new_description = (
            get_purpose_description_for_credit_card_reimbursement_payroll_memos(
                transaction.transaction_type_identifier, has_itemized_children
            )
        )
        if new_description:
            parent.get_schedule().__class__.objects.filter(
                transaction__id=parent.id
            ).update(expenditure_purpose_descrip=new_description)


def update_parent_purpose_description_for_candidate_in_kind_out(
    transaction: Transaction,
):
    parent = transaction.parent_transaction
    if (
        not parent
        or parent.transaction_type_identifier
        != "IN_KIND_OUT_CONTRIBUTION_FROM_CANDIDATE"
    ):
        return

    grandparent = parent.parent_transaction
    candidate_text = ""
    if grandparent:
        schedule_a = ScheduleA.objects.filter(transaction__id=grandparent.id).first()
        parent_purpose = (
            schedule_a.contribution_purpose_descrip
            if schedule_a and schedule_a.contribution_purpose_descrip
            else ""
        )
        prefix = "Candidate In-kind: "
        candidate_text = (
            parent_purpose[len(prefix) :]
            if parent_purpose.startswith(prefix)
            else parent_purpose
        )

    clause = f"Candidate In-kind: {candidate_text}".strip()
    has_itemized_children = parent.children.filter(itemized=True).exists()
    parenthetical = (
        " (See below)"
        if has_itemized_children
        else " (Memo entries do not meet itemization threshold)"
    )
    full_description = clause + parenthetical
    if len(full_description) > 100:
        clause = clause[: 97 - len(parenthetical)] + "..."
        full_description = clause + parenthetical

    ScheduleB.objects.filter(transaction__id=parent.id).update(
        expenditure_purpose_descrip=full_description
    )


def get_purpose_description_for_credit_card_reimbursement_payroll_memos(
    transaction_type_identifier, has_itemized_children: bool
):
    if transaction_type_identifier in CREDIT_CARD_PAYMENT_MEMOS:
        return (
            "Credit Card Memo: See Below"
            if has_itemized_children
            else ("Credit card memo entries do not meet itemization threshold.")
        )
    elif transaction_type_identifier in STAFF_REIMBURSEMENT_MEMOS:
        return (
            "Reimbursement Memo: See Below"
            if has_itemized_children
            else ("Reimbursement memo entries do not meet itemization threshold.")
        )
    elif transaction_type_identifier in PAYMENT_TO_PAYROLL_MEMOS:
        return (
            "Payroll Memo: See Below"
            if has_itemized_children
            else ("Payroll memo entries do not meet itemization threshold.")
        )
    return None


def get_new_description_clause(
    memo_prefix: str, commmittee_name: str, transaction_id: str
):
    """Generate Django Expression to update the contribution_purpose_descrip field"""

    """Create descriptions to be used by different dependents."""
    (
        child_update,
        attribution_update,
        partnership_no_children_update,
        partnership_with_children_update,
    ) = get_jf_transfer_descriptions(memo_prefix, commmittee_name)

    partnership_case = Case(
        When(HAS_CHILDREN, then=Value(partnership_with_children_update)),
        default=Value(partnership_no_children_update),
    )
    child_case = Case(
        When(
            transaction__transaction_type_identifier__in=PARTNERSHIP_MEMOS,
            then=partnership_case,
        ),
        default=Value(child_update),
    )
    return Case(
        When(
            transaction__parent_transaction_id=transaction_id,
            then=child_case,
        ),
        default=Value(attribution_update),
    )


def get_jf_transfer_descriptions(memo_prefix: str, commmittee_name: str):
    """Generate descriptions for the dependent transactions of a joint
    fundraising transfer. There are 4 descriptions:
    1. The description for most children transactions (ex: "JF Memo: Committee Name")
    2. The description for grandchildren transactions
        (ex: "JF Memo: Committee Name (Partnership Attribution)")
    3. The description for partnership memos with no grandchildren
        (ex: "JF Memo: Committee Name (Partnership attributions do not meet
          itemization threshold)")
    4. The description for partnership memos with grandchildren
        (ex: "JF Memo: Committee Name (See Partnership Attribution(s) below)")
    """
    committee_clause = " ".join(filter(None, [memo_prefix, commmittee_name]))
    attribution_description = get_truncated_description(
        committee_clause, "(Partnership Attribution)"
    )
    partnership_description_no_children = get_truncated_description(
        committee_clause, "(Partnership attributions do not meet itemization threshold)"
    )
    partnership_description_with_children = get_truncated_description(
        committee_clause, "(See Partnership Attribution(s) below)"
    )

    return (
        committee_clause,
        attribution_description,
        partnership_description_no_children,
        partnership_description_with_children,
    )


def get_truncated_description(description: str, parenthetical: str):
    """Truncate the description to fit within the 100 character limit
    and append a parenthetical."""
    if len(" ".join(filter(None, [description, parenthetical]))) > 100:
        description = description[: 96 - len(parenthetical)] + "..."
    return " ".join(filter(None, [description, parenthetical]))


# Dictionary of joint fundraising and authorized committee transfer dependencies.
# Each key is a transaction type identifier that has dependent transactions.
# The prefix is the same across all dependent transactions.
# Specifies grandchildren because their description includes a parenthetical.
JF_TRANSFER_DEPENDENCIES = {
    "AUTHORIZED_COMMITTEE_TRANSFER": {
        "prefix": "Authorized Committee Memo:",
        "children": [
            "INDIVIDUAL_AC_TRANSFER_MEMO",
            "PAC_AC_TRANSFER_MEMO",
            "PARTY_AC_TRANSFER_MEMO",
            "TRIBAL_AC_TRANSFER_MEMO",
            "UNREGISTERED_ORGANIZATION_AC_TRANSFER_MEMO",
        ],
        "grandchildren": ["PARTNERSHIP_ATTRIBUTION_AC_TRANSFER_MEMO"],
    },
    "JOINT_FUNDRAISING_TRANSFER": {
        "prefix": "JF Memo:",
        "children": [
            "INDIVIDUAL_JF_TRANSFER_MEMO",
            "PAC_JF_TRANSFER_MEMO",
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            "PARTY_JF_TRANSFER_MEMO",
            "TRIBAL_JF_TRANSFER_MEMO",
            "UNREGISTERED_ORGANIZATION_JF_TRANSFER_MEMO",
        ],
        "grandchildren": ["PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO"],
    },
    "JF_TRANSFER_NATIONAL_PARTY_CONVENTION_ACCOUNT": {
        "prefix": "Pres. Nominating Convention Account JF Memo:",
        "children": [
            "INDIVIDUAL_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
            "PAC_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
            "PARTNERSHIP_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
            "TRIBAL_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
        ],
        "grandchildren": [
            "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO"
        ],
    },
    "JF_TRANSFER_NATIONAL_PARTY_HEADQUARTERS_ACCOUNT": {
        "prefix": "Headquarters Buildings Account JF Memo:",
        "children": [
            "INDIVIDUAL_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
            "PAC_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
            "PARTNERSHIP_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
            "TRIBAL_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
        ],
        "grandchildren": [
            "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO"
        ],
    },
    "JF_TRANSFER_NATIONAL_PARTY_RECOUNT_ACCOUNT": {
        "prefix": "Recount/Legal Proceedings Account JF Memo:",
        "children": [
            "INDIVIDUAL_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
            "PAC_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
            "PARTNERSHIP_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
            "TRIBAL_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
        ],
        "grandchildren": [
            "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO"
        ],
    },
}

# List of transaction types that are partnership memos.
PARTNERSHIP_MEMOS = [
    "PARTNERSHIP_JF_TRANSFER_MEMO",
    "PARTNERSHIP_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
    "PARTNERSHIP_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
    "PARTNERSHIP_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
]

# List of transaction types that are partnership attributions.
PARTNERSHIP_ATTRIBUTIONS = [
    "PARTNERSHIP_ATTRIBUTION",
    "PARTNERSHIP_ATTRIBUTION_AC_TRANSFER_MEMO",
    "PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO",
    "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_CONVENTION_JF_TRANSFER_MEMO",
    "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_HEADQUARTERS_JF_TRANSFER_MEMO",
    "PARTNERSHIP_ATTRIBUTION_NATIONAL_PARTY_RECOUNT_JF_TRANSFER_MEMO",
]

CREDIT_CARD_PAYMENT_MEMOS = [
    "FEDERAL_ELECTION_ACTIVITY_CREDIT_CARD_PAYMENT_MEMO",
    "INDEPENDENT_EXPENDITURE_CREDIT_CARD_PAYMENT_MEMO",
    "NON_CONTRIBUTION_ACCOUNT_CREDIT_CARD_PAYMENT_MEMO",
    "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT_MEMO",
    "OTHER_DISBURSEMENT_CREDIT_CARD_PAYMENT_MEMO",
]

PAYMENT_TO_PAYROLL_MEMOS = [
    "FEDERAL_ELECTION_ACTIVITY_PAYMENT_TO_PAYROLL_MEMO",
    "INDEPENDENT_EXPENDITURE_PAYMENT_TO_PAYROLL_MEMO",
    "NON_CONTRIBUTION_ACCOUNT_PAYMENT_TO_PAYROLL_MEMO",
    "OPERATING_EXPENDITURE_PAYMENT_TO_PAYROLL_MEMO",
    "OTHER_DISBURSEMENT_PAYMENT_TO_PAYROLL_MEMO",
]

STAFF_REIMBURSEMENT_MEMOS = [
    "FEDERAL_ELECTION_ACTIVITY_STAFF_REIMBURSEMENT_MEMO",
    "INDEPENDENT_EXPENDITURE_STAFF_REIMBURSEMENT_MEMO",
    "NON_CONTRIBUTION_ACCOUNT_STAFF_REIMBURSEMENT_MEMO",
    "OPERATING_EXPENDITURE_STAFF_REIMBURSEMENT_MEMO",
    "OTHER_DISBURSEMENT_STAFF_REIMBURSEMENT_MEMO",
]

# Subquery to check if a transaction has children.
HAS_CHILDREN = Exists(
    Transaction.objects.filter(
        parent_transaction_id=OuterRef("transaction__id"), itemized=True
    ).values("id")[:1]
)
