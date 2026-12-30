from ..views import Form6ViewSet
from fecfiler.user.models import User
from fecfiler.committee_accounts.models import CommitteeAccount
from fecfiler.reports.tests.utils import create_form6
from fecfiler.shared.viewset_test import FecfilerViewSetTest
from fecfiler.web_services.models import FECStatus, UploadSubmission


class Form6ViewSetTest(FecfilerViewSetTest):

    def setUp(self):
        self.committee = CommitteeAccount.objects.create(committee_id="C00000000")
        user = User.objects.create(email="test@fec.gov", username="gov")
        super().set_default_user(user)
        super().set_default_committee(self.committee)
        super().setUp()

        self.test_name_1 = "test_name_1"
        self.test_name_2 = "test_name_2"
        self.test_name_3 = "test_name_3"

        self.f6_report_1 = create_form6(self.committee, data={"name": self.test_name_1})
        self.f6_report_2 = create_form6(self.committee, data={"name": self.test_name_2})
        self.f6_report_3 = create_form6(self.committee, data={"name": self.test_name_3})

    def test_validation_check_duplicate_name(self):
        params = f"?name=test_name_2&exclude_ids={self.f6_report_1.id}"
        response = self.send_viewset_get_request(
            "/api/v1/reports/form-6/validation_check/" + params,
            Form6ViewSet,
            "validation_check",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["valid"])

    def test_list_in_progress(self):
        submission = UploadSubmission.objects.create(
            fec_status=FECStatus.ACCEPTED,
        )
        self.f6_report_1.upload_submission = submission
        self.f6_report_1.save()
        response = self.send_viewset_get_request(
            "/api/v1/reports/form-6/?in_progress=true",
            Form6ViewSet,
            "list",
        )
        self.assertEqual(response.status_code, 200)
        report_ids = [r["id"] for r in response.data["results"]]
        self.assertNotIn(str(self.f6_report_1.id), report_ids)
        self.assertIn(str(self.f6_report_2.id), report_ids)
        self.assertIn(str(self.f6_report_3.id), report_ids)
