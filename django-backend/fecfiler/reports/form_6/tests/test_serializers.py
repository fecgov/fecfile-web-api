from uuid import UUID
from django.test import TestCase

from fecfiler.reports.form_6.models import Form6
from ..serializers import (
    Form6Serializer,
)
from fecfiler.user.models import User
from fecfiler.committee_accounts.models import CommitteeAccount
from rest_framework.test import APIRequestFactory
from rest_framework.request import Request
from rest_framework.parsers import JSONParser


class F6SerializerTestCase(TestCase):
    fixtures = ["C01234567_user_and_committee"]

    def setUp(self):
        self.valid_f6_report = {
            "form_type": "F6N",
            "signer_last_name": "test_signer_last_name_1",
            "signer_first_name": "test_signer_first_name_1",
            "date_signed": "2023-11-1",
            "original_amendment_date": "2023-11-01",
            "fields_to_validate": [f.name for f in Form6._meta.get_fields()],
        }

        self.factory = APIRequestFactory()
        self.user = User.objects.get(id="12345678-aaaa-bbbb-cccc-111122223333")

        wsgi_request = self.factory.post(
            "/",
            data={"committee_account": UUID("11111111-2222-3333-4444-555555555555")},
            format="json",
        )
        self.mock_request = Request(wsgi_request, parsers=[JSONParser()])
        self.mock_request.user = User.objects.get(
            id="12345678-aaaa-bbbb-cccc-111122223333"
        )

        self.mock_request.session = {
            "committee_uuid": "11111111-2222-3333-4444-555555555555",
            "committee_id": "C01234567",
        }

    def test_serializer_validate(self):
        valid_serializer = Form6Serializer(
            data=self.valid_f6_report,
            context={
                "request": self.mock_request,
            },
        )
        self.assertTrue(valid_serializer.is_valid(raise_exception=True))

        from fecfiler.reports.tests.utils import create_form6

        test_committee = CommitteeAccount.objects.get(
            id="11111111-2222-3333-4444-555555555555"
        )
        test_duplicate_name = "test_name_1"
        create_form6(test_committee, data={"name": test_duplicate_name})
        invalid_f6_report = {
            "form_type": "F6N",
            "name": test_duplicate_name,
            "signer_last_name": "test_signer_last_name_1",
            "signer_first_name": "test_signer_first_name_1",
            "date_signed": "2023-11-1",
            "original_amendment_date": "2023-11-01",
            "fields_to_validate": [f.name for f in Form6._meta.get_fields()],
        }
        invalid_serializer = Form6Serializer(
            data=invalid_f6_report,
            context={
                "request": self.mock_request,
            },
        )
        self.assertFalse(invalid_serializer.is_valid())
        self.assertIsNotNone(invalid_serializer.errors["name"])
