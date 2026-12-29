from django.db import transaction
from fecfiler.reports.models import Report
from fecfiler.reports.form_6.models import Form6
from fecfiler.reports.serializers import ReportSerializer
from fecfiler.shared.utilities import get_model_data
from rest_framework.serializers import CharField, DateField
from rest_framework.exceptions import ValidationError
import structlog

logger = structlog.get_logger(__name__)


class Form6Serializer(ReportSerializer):
    schema_name = "F6"

    original_amendment_date = DateField(required=False, allow_null=True)
    name = CharField(required=False, allow_null=True)
    signer_last_name = CharField(required=False, allow_null=True)
    signer_first_name = CharField(required=False, allow_null=True)
    signer_middle_name = CharField(required=False, allow_null=True)
    signer_prefix = CharField(required=False, allow_null=True)
    signer_suffix = CharField(required=False, allow_null=True)

    def to_internal_value(self, data):
        internal = super().to_internal_value(data)
        report = ReportSerializer(context=self.context).to_internal_value(data)
        internal.update(report)
        return internal

    def create(self, validated_data: dict):
        with transaction.atomic():
            form_6_data = get_model_data(validated_data, Form6)
            form_6 = Form6.objects.create(**form_6_data)
            report_data = get_model_data(validated_data, Report)
            report_data["form_6_id"] = form_6.id
            report = super().create(report_data)
            return report

    def update(self, instance, validated_data: dict):
        with transaction.atomic():
            for attr, value in validated_data.items():
                if attr != "id":
                    setattr(instance.form_6, attr, value)
            instance.form_6.save()
            updated = super().update(instance, validated_data)
            return updated

    def validate(self, data):
        self._context = self.context.copy()
        self._context["fields_to_ignore"] = self._context.get(
            "fields_to_ignore", ["filer_committee_id_number"]
        )
        request = self.context.get("request", None)

        committee_account = request.data.get("committee_account")
        if committee_account is None:
            raise ValidationError("Committee account context is required.")
        form_6_name = data.get("name")
        form_6_id = self.instance.form_6.id if self.instance else None

        name_used = Form6.objects.filter(
            name=form_6_name, report__committee_account=committee_account
        )

        if form_6_id:
            name_used = name_used.exclude(id=form_6_id)

        if name_used.exists():
            raise ValidationError(
                {
                    "name": (
                        f'A Form 6 with name "{form_6_name}"',
                        "already exists for this committee.",
                    )
                }
            )

        return super().validate(data)

    class Meta(ReportSerializer.Meta):
        fields = (
            ReportSerializer.Meta.get_fields()
            + [f.name for f in Form6._meta.get_fields() if f.name not in ["report"]]
            + ["fields_to_validate"]
        )

        read_only_fields = ["id", "created", "updated"]
