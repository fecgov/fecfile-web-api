import uuid
from django.db.models import Model, UUIDField, DateField, CharField
from django.db import models
import structlog

logger = structlog.get_logger(__name__)


class Form6(Model):
    """Generated model from json schema"""

    id = UUIDField(
        default=uuid.uuid4,
        editable=False,
        primary_key=True,
        serialize=False,
        unique=True,
    )

    original_amendment_date = DateField(null=True, blank=True)
    name = CharField(max_length=49, null=False, blank=False)

    signer_last_name = models.TextField(null=True, blank=True)
    signer_first_name = models.TextField(null=True, blank=True)
    signer_middle_name = models.TextField(null=True, blank=True)
    signer_prefix = models.TextField(null=True, blank=True)
    signer_suffix = models.TextField(null=True, blank=True)

    class Meta:
        app_label = "reports"
