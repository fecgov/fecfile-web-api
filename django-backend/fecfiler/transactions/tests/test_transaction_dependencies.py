from django.test import TestCase
from fecfiler.committee_accounts.models import CommitteeAccount
from fecfiler.contacts.models import Contact
from fecfiler.transactions.transaction_dependencies import (
    get_jf_transfer_descriptions,
    update_dependent_children,
    update_dependent_parent_purpose_description_if_needed,
    update_parent_purpose_description_for_candidate_in_kind_out,
)
from fecfiler.transactions.tests.utils import create_schedule_a, create_schedule_b


class TransactionDependenciesTestCase(TestCase):
    def setUp(self):
        self.committee = CommitteeAccount.objects.create(committee_id="C00000000")
        self.parent_contact = Contact.objects.create(
            committee_account_id=self.committee.id, name="Parent Contact"
        )

    def test_get_jf_transfer_descriptions(self):
        """Test just the logic of generating all the descriptions"""
        memo_prefix = "JF Memo:"
        committee_name = "Committee Name"
        expected = (
            "JF Memo: Committee Name",
            "JF Memo: Committee Name (Partnership Attribution)",
            "JF Memo: Committee Name (Partnership attributions do"
            + " not meet itemization threshold)",
            "JF Memo: Committee Name (See Partnership Attribution(s) below)",
        )
        self.assertEqual(
            get_jf_transfer_descriptions(memo_prefix, committee_name), expected
        )

        memo_prefix = "Pres. Nominating Convention Account JF Memo:"
        committee_name = (
            "Committee Name That Is "
            + "reeeeeeeeeeeeeeeeeeeeeeaaaaaaaaaaaaaaaaaaaaaaally Long"
        )
        expected = (
            "Pres. Nominating Convention Account JF Memo:"
            + " Committee Name That Is"
            + " reeeeeeeeeeeeeeeeeeeeeeaaaaaaaaaaaaaaaaaaaaaaally Long",
            "Pres. Nominating Convention Account JF Memo:"
            + " Committee Name That Is ree... (Partnership Attribution)",
            "Pres. Nominating Convention Account"
            + " ... (Partnership attributions do not meet itemization threshold)",
            "Pres. Nominating Convention Account JF Memo:"
            + " Committee Nam... (See Partnership Attribution(s) below)",
        )
        self.assertEqual(
            get_jf_transfer_descriptions(memo_prefix, committee_name), expected
        )

    def test_jf_memo(self):
        """Test the full process of updating the description for a JF memo"""
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        jf_memo = create_schedule_a(
            "INDIVIDUAL_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        jf_memo.parent_transaction = jf_transfer
        jf_memo.save()
        self.assertIsNone(jf_memo.schedule_a.contribution_purpose_descrip)
        update_dependent_children(jf_transfer)
        jf_memo.refresh_from_db()
        self.assertEqual(
            jf_memo.schedule_a.contribution_purpose_descrip,
            "JF Memo: Parent Contact",
        )

    def test_jf_partnership_memo(self):
        """Test that Tier 1 JF update does not add a prefix to JF partnership memo"""
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo.schedule_a.contribution_purpose_descrip = (
            "Partnership attributions do not meet itemization threshold"
        )
        partnership_memo.schedule_a.save()
        partnership_memo.parent_transaction = jf_transfer
        partnership_memo.save()
        update_dependent_children(jf_transfer)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

    def test_jf_partnership_memo_with_attribution(self):
        """Test Tier 1 JF update leaves Tier 2 partnership memo unchanged
        and updates Tier 3"""
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo.schedule_a.contribution_purpose_descrip = (
            "See Partnership Attribution(s) below"
        )
        partnership_memo.schedule_a.save()
        partnership_memo.parent_transaction = jf_transfer
        partnership_memo.save()
        attribution_memo = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        attribution_memo.parent_transaction = partnership_memo
        attribution_memo.save()
        self.assertIsNone(attribution_memo.schedule_a.contribution_purpose_descrip)
        update_dependent_children(jf_transfer)
        partnership_memo.refresh_from_db()
        attribution_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )
        self.assertEqual(
            attribution_memo.schedule_a.contribution_purpose_descrip,
            "JF Memo: Parent Contact (Partnership Attribution)",
        )

    def test_update_dependent_parents(self):
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        partnership_memo.parent_transaction = jf_transfer
        partnership_memo.save()
        attribution_memo = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
        )
        attribution_memo.parent_transaction = partnership_memo
        attribution_memo.save()
        self.assertIsNone(partnership_memo.schedule_a.contribution_purpose_descrip)
        self.assertIsNone(attribution_memo.schedule_a.contribution_purpose_descrip)
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )
        attribution_memo.delete()
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

    def test_partnership_receipt(self):
        parent = create_schedule_a(
            "PARTNERSHIP_RECEIPT",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
            "GENERAL",
            False,
            None,
            None,
            None,
            None,
            "(Partnership attributions do not meet itemization threshold)",
        )
        partnership_attribution = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            100,
            "GENERAL",
            False,
            None,
            None,
            parent.id,
        )

        update_dependent_parent_purpose_description_if_needed(partnership_attribution)
        parent.refresh_from_db()
        self.assertEqual(
            parent.schedule_a.contribution_purpose_descrip,
            "(Partnership attributions do not meet itemization threshold)",
        )

        partnership_attribution.contribution_amount = 1000
        partnership_attribution.force_itemized = True
        partnership_attribution.itemized = True
        partnership_attribution.save()
        update_dependent_parent_purpose_description_if_needed(partnership_attribution)
        parent.refresh_from_db()
        self.assertEqual(
            parent.schedule_a.contribution_purpose_descrip,
            "(See Partnership Attribution(s) below)",
        )

        partnership_attribution.delete()
        update_dependent_parent_purpose_description_if_needed(partnership_attribution)
        parent.refresh_from_db()

        self.assertEqual(
            parent.schedule_a.contribution_purpose_descrip,
            "(Partnership attributions do not meet itemization threshold)",
        )

    def test_update_parent_purpose_description_for_credit_card_memo(self):
        credit_card_payment = create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            500,
        )
        credit_card_payment_memo = create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT_MEMO",
            self.committee,
            self.parent_contact,
            "2020-01-01",
            50,
        )
        credit_card_payment_memo.parent_transaction = credit_card_payment
        credit_card_payment_memo.save()
        self.assertIsNone(credit_card_payment.schedule_b.expenditure_purpose_descrip)
        update_dependent_parent_purpose_description_if_needed(credit_card_payment_memo)
        credit_card_payment.refresh_from_db()
        self.assertEqual(
            credit_card_payment.schedule_b.expenditure_purpose_descrip,
            "Credit Card Memo: See Below",
        )
        credit_card_payment_memo.delete()
        update_dependent_parent_purpose_description_if_needed(credit_card_payment_memo)
        credit_card_payment.refresh_from_db()
        self.assertEqual(
            credit_card_payment.schedule_b.expenditure_purpose_descrip,
            "Credit card memo entries do not meet itemization threshold.",
        )

    def test_update_parent_purpose_description_for_candidate_in_kind_out(self):
        candidate_contribution = create_schedule_a(
            "INDIVIDUAL",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
            purpose_description="Candidate In-kind: Food and lodging",
        )
        in_kind_out = create_schedule_b(
            "IN_KIND_OUT_CONTRIBUTION_FROM_CANDIDATE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        in_kind_out.parent_transaction = candidate_contribution
        in_kind_out.save()
        memo = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        memo.parent_transaction = in_kind_out
        memo.force_itemized = True
        memo.itemized = True
        memo.save()

        update_parent_purpose_description_for_candidate_in_kind_out(memo)
        in_kind_out.refresh_from_db()
        self.assertEqual(
            in_kind_out.schedule_b.expenditure_purpose_descrip,
            "Candidate In-kind: Food and lodging (See below)",
        )

        memo.force_itemized = False
        memo.itemized = False
        memo.save()
        update_parent_purpose_description_for_candidate_in_kind_out(memo)
        in_kind_out.refresh_from_db()
        self.assertEqual(
            in_kind_out.schedule_b.expenditure_purpose_descrip,
            "Candidate In-kind: Food and lodging "
            "(Memo entries do not meet itemization threshold)",
        )

    def test_update_candidate_in_kind_description_without_grandparent_and_truncates(
        self,
    ):
        in_kind_out = create_schedule_b(
            "IN_KIND_OUT_CONTRIBUTION_FROM_CANDIDATE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        memo = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        memo.parent_transaction = in_kind_out
        memo.save()

        update_parent_purpose_description_for_candidate_in_kind_out(memo)
        in_kind_out.refresh_from_db()
        self.assertEqual(
            in_kind_out.schedule_b.expenditure_purpose_descrip,
            "Candidate In-kind: (Memo entries do not meet itemization threshold)",
        )

        candidate_contribution = create_schedule_a(
            "INDIVIDUAL",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
            purpose_description="A" * 150,
        )
        long_in_kind_out = create_schedule_b(
            "IN_KIND_OUT_CONTRIBUTION_FROM_CANDIDATE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        long_in_kind_out.parent_transaction = candidate_contribution
        long_in_kind_out.save()
        long_memo = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        long_memo.parent_transaction = long_in_kind_out
        long_memo.force_itemized = False
        long_memo.itemized = False
        long_memo.save()

        update_parent_purpose_description_for_candidate_in_kind_out(long_memo)
        long_in_kind_out.refresh_from_db()
        description = long_in_kind_out.schedule_b.expenditure_purpose_descrip
        self.assertEqual(len(description), 100)
        self.assertTrue(
            description.endswith("... (Memo entries do not meet itemization threshold)")
        )

    def test_update_candidate_in_kind_description_ignores_other_parent_types(self):
        no_parent = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        update_parent_purpose_description_for_candidate_in_kind_out(no_parent)

        other_parent = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        memo = create_schedule_b(
            "OPERATING_EXPENDITURE",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
        )
        memo.parent_transaction = other_parent
        memo.save()
        update_parent_purpose_description_for_candidate_in_kind_out(memo)
        other_parent.refresh_from_db()
        self.assertIsNone(other_parent.schedule_b.expenditure_purpose_descrip)

    def test_ac_transfer_partnership_memo_and_attribution(self):
        """Test tier 2 and tier 3 AC partnership descriptions and tier 1 cascade."""
        ac_transfer = create_schedule_a(
            "AUTHORIZED_COMMITTEE_TRANSFER",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            1000,
        )
        partnership_memo = create_schedule_a(
            "PARTNERSHIP_AC_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            500,
        )
        partnership_memo.schedule_a.contribution_purpose_descrip = (
            "Partnership attributions do not meet itemization threshold"
        )
        partnership_memo.schedule_a.save()
        partnership_memo.parent_transaction = ac_transfer
        partnership_memo.save()

        # Tier 1 update should NOT add a prefix to tier 2 partnership memo
        update_dependent_children(ac_transfer)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

        # Add unitemized attribution child -> tier 2 still says does not meet threshold
        attribution_memo = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION_AC_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
            itemized=False,
        )
        attribution_memo.parent_transaction = partnership_memo
        attribution_memo.save()

        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

        # Itemize attribution child -> tier 2 updates to "See Partnership Attribution(s)"
        attribution_memo.force_itemized = True
        attribution_memo.itemized = True
        attribution_memo.save()
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )

        # Update tier 1 committee name -> cascades to tier 3, leaves tier 2 unchanged
        self.parent_contact.name = "Short Cmte"
        self.parent_contact.save()
        ac_transfer.refresh_from_db()
        update_dependent_children(ac_transfer)
        partnership_memo.refresh_from_db()
        attribution_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )
        self.assertEqual(
            attribution_memo.schedule_a.contribution_purpose_descrip,
            "Authorized Committee Memo: Short Cmte (Partnership Attribution)",
        )

        # Delete attribution child -> tier 2 reverts to threshold message
        attribution_memo.delete()
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

    def test_f3_jf_partnership_memo_purpose_description_cascade(self):
        """Form 3 Tier 2 PARTNERSHIP_JF_TRANSFER_MEMO has no JF Memo prefix,
        while Tier 3 PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO keeps the JF Memo prefix."""
        from fecfiler.reports.tests.utils import create_form3

        report = create_form3(self.committee, "2024-01-01", "2024-03-31")

        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            5000,
        )
        jf_transfer.set_reports([report.id])

        partnership_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            500,
        )
        partnership_memo.schedule_a.contribution_purpose_descrip = (
            "Partnership attributions do not meet itemization threshold"
        )
        partnership_memo.schedule_a.save()
        partnership_memo.parent_transaction = jf_transfer
        partnership_memo.save()
        partnership_memo.set_reports([report.id])

        # Tier 1 update should NOT add a prefix to Form 3 tier 2 partnership memo
        update_dependent_children(jf_transfer)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

        # Add unitemized attribution child -> tier 2 still says does not meet threshold
        attribution_memo = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO",
            self.committee,
            self.parent_contact,
            "2024-01-01",
            100,
            itemized=False,
        )
        attribution_memo.parent_transaction = partnership_memo
        attribution_memo.save()
        attribution_memo.set_reports([report.id])

        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )

        # Itemize attr child -> tier 2 updates to "See Partnership Attribution(s) below"
        attribution_memo.force_itemized = True
        attribution_memo.itemized = True
        attribution_memo.save()
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )

        # Update tier 1 committee name -> cascades to tier 3, leaves tier 2 unchanged
        self.parent_contact.name = "Short Cmte"
        self.parent_contact.save()
        jf_transfer.refresh_from_db()
        update_dependent_children(jf_transfer)
        partnership_memo.refresh_from_db()
        attribution_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "See Partnership Attribution(s) below",
        )
        self.assertEqual(
            attribution_memo.schedule_a.contribution_purpose_descrip,
            "JF Memo: Short Cmte (Partnership Attribution)",
        )

        # Delete attribution child -> tier 2 reverts to threshold message
        attribution_memo.delete()
        update_dependent_parent_purpose_description_if_needed(attribution_memo)
        partnership_memo.refresh_from_db()
        self.assertEqual(
            partnership_memo.schedule_a.contribution_purpose_descrip,
            "Partnership attributions do not meet itemization threshold",
        )
