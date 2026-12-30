from django.forms import BooleanField
from django.db.models import Exists, OuterRef, Q
from fecfiler.transactions.models import Transaction
from fecfiler.reports.models import Form1M
import structlog

from fecfiler.committee_accounts.serializers import CommitteeOwnedSerializer
from fecfiler.shared.utilities import get_model_data
from fecfiler.validation import serializers
from rest_framework.serializers import (
    UUIDField,
)
from rest_framework.exceptions import ValidationError

from .models import Contact

logger = structlog.get_logger(__name__)


def create_or_update_contact(validated_data: dict, contact_key, user_committee_id):
    if not user_committee_id:
        raise Exception("Tried to save contact without user_committee_id")

    contact_data = validated_data.pop(contact_key, None)
    contact_id = validated_data.get(contact_key + "_id", None)
    contact = None

    if contact_data:
        contact_data = get_model_data(contact_data, Contact)
        contact_data["committee_account_id"] = user_committee_id
        contact_data.pop("committee_account", None)

        if contact_id:
            updated = Contact.objects.filter(
                id=contact_id, committee_account_id=user_committee_id
            ).update(**contact_data)
            if updated == 0:
                raise ValidationError(f"Contact {contact_id} could not be found.")
            contact = Contact.objects.get(
                id=contact_id, committee_account_id=user_committee_id
            )
        else:
            contact = Contact.objects.create(**contact_data)
            validated_data[contact_key + "_id"] = contact.id

    return contact


class ContactSerializer(
    serializers.FecSchemaValidatorSerializerMixin, CommitteeOwnedSerializer
):
    id = UUIDField(required=False, read_only=True)
    contact_value = dict(
        COM="Committee",
        IND="Individual",
        ORG="Organization",
        CAN="Candidate",
    )

    # Contains the number of transactions linked to the contact
    has_transaction_or_report = BooleanField(required=False)

    def to_representation(self, instance, depth=0):
        representation = super().to_representation(instance)
        query = Contact.objects.filter(
            Q(id=representation["id"]),
            (
                Q(
                    Exists(
                        Transaction.objects.filter(
                            Q(contact_1_id=OuterRef("id"))
                            | Q(contact_2_id=OuterRef("id"))
                            | Q(contact_3_id=OuterRef("id"))
                            | Q(contact_4_id=OuterRef("id"))
                            | Q(contact_5_id=OuterRef("id"))
                        )
                    )
                )
                | Q(
                    Exists(
                        Form1M.objects.filter(
                            Q(contact_affiliated_id=OuterRef("id"))
                            | Q(contact_candidate_I_id=OuterRef("id"))
                            | Q(contact_candidate_II_id=OuterRef("id"))
                            | Q(contact_candidate_III_id=OuterRef("id"))
                            | Q(contact_candidate_IV_id=OuterRef("id"))
                            | Q(contact_candidate_V_id=OuterRef("id"))
                        )
                    )
                )
            ),
        )

        if self.context.get("request") and "contacts" in self.context["request"].path:
            representation["has_transaction_or_report"] = query.exists()

        return representation

    def get_schema_name(self, data):
        return f"Contact_{self.contact_value[data.get('type', None)]}"

    def validate(self, data):
        if not getattr(self.parent, "validates_nested_contact_fec_ids", False):
            existing_contact_id = self.instance.id if self.instance is not None else None
            validate_fec_id_uniqueness(data, existing_contact_id)
        return super().validate(data)

    class Meta:
        model = Contact
        fields = [
            f.name
            for f in Contact._meta.get_fields()
            if f.name
            not in [
                "deleted",
                "transaction",
                "contact_1_transaction_set",
                "contact_2_transaction_set",
                "contact_3_transaction_set",
                "contact_4_transaction_set",
                "contact_5_transaction_set",
                "contact_affiliated_transaction_set",
                "contact_candidate_I_transaction_set",
                "contact_candidate_II_transaction_set",
                "contact_candidate_III_transaction_set",
                "contact_candidate_IV_transaction_set",
                "contact_candidate_V_transaction_set",
            ]
        ]
        read_only_fields = [
            "deleted",
            "created",
            "updated",
        ]


class ContactCommitteeValidationMixin:
    """Mixin to validate that contact ids belongs to
    the serializer's committee_account."""

    def validate_contact_committee_ownership(self, data, contact_fields):
        if isinstance(contact_fields, str):
            contact_fields = [contact_fields]

        committee_account = data.get("committee_account")
        errors = {}

        for contact_field in contact_fields:
            contact = data.get(contact_field)
            contact_id = data.get(f"{contact_field}_id")

            if not contact_id:
                continue

            if (
                contact
                and contact.get("id") is not None
                and contact.get("id") != contact_id
            ):
                errors[contact_field] = (
                    f"{contact_field}_id does not match the id in {contact_field}"
                )
                continue

            exists = Contact.objects.filter(
                id=contact_id, committee_account=committee_account
            ).exists()

            if not exists:
                errors[contact_field] = "Invalid contact id or contact."

        if errors:
            raise ValidationError(errors)


def validate_fec_id_uniqueness(contact_data, existing_contact_id=None):
    matches = (
        Contact.objects.exclude(id=existing_contact_id)
        .filter(committee_account=contact_data.get("committee_account"))
        .filter(
            Q(candidate_id=contact_data.get("candidate_id"), candidate_id__isnull=False)
            | Q(committee_id=contact_data.get("committee_id"), committee_id__isnull=False)
        )
    )

    if matches.exists():
        raise ValidationError({"fec_id": ["FEC Ids must be unique"]})
