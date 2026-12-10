from decimal import Decimal
from rest_framework import status
from rest_framework.request import HttpRequest, Request
from fecfiler.user.models import User
from fecfiler.reports.models import Report
import json
from datetime import date
from copy import deepcopy
from fecfiler.transactions.views import TransactionViewSet, TransactionOrderingFilter
from fecfiler.transactions.models import Transaction
from fecfiler.committee_accounts.models import CommitteeAccount
from fecfiler.contacts.models import Contact, ContactType
from fecfiler.election_cycles.models import ElectionCycle
from fecfiler.reports.tests.utils import create_form3x
from fecfiler.transactions.utils_aggregation_service import calculate_loan_payment_to_date
from fecfiler.contacts.tests.utils import (
    create_test_committee_contact,
    create_test_individual_contact,
    create_test_candidate_contact,
    create_test_organization_contact,
)
from fecfiler.transactions.tests.utils import (
    create_schedule_a,
    create_schedule_b,
    create_loan,
    create_debt,
    create_ie,
    create_schedule_f,
    gen_schedule_f_request_data,
)
from fecfiler.transactions.serializers import TransactionSerializer
from fecfiler.shared.viewset_test import FecfilerViewSetTest
from fecfiler.transactions.aggregation import (
    process_aggregation_for_debts,
    process_aggregation_by_payee_candidate,
)
from fecfiler.transactions.schedule_d.views import create_in_future_reports
from fecfiler.web_services.summary.tasks import CalculationState
import structlog

logger = structlog.get_logger(__name__)


class TransactionViewsTestCase(FecfilerViewSetTest):

    json_content_type = "application/json"

    @classmethod
    def setUpClass(cls):
        return super().setUpClass()

    def setUp(self):
        self.committee = CommitteeAccount.objects.create(committee_id="C00000000")
        self.user = User.objects.create(email="test@fec.gov", username="gov")
        super().set_default_user(self.user)
        super().set_default_committee(self.committee)
        super().setUp()

        self.q1_report = create_form3x(self.committee, "2024-01-01", "2024-02-01", {})
        self.q2_report = create_form3x(self.committee, "2024-02-02", "2024-03-01", {})
        self.contact_1 = create_test_individual_contact(
            "last name",
            "First name",
            self.committee.id,
            {
                "street_1": "123 test street",
                "city": "testville",
                "state": "AK",
                "zip": "12345",
            },
        )
        self.contact_2 = create_test_candidate_contact(
            "last name", "First name", self.committee.id, "H8MA03131", "S", "AK", "01"
        )
        self.contact_3 = create_test_individual_contact(
            "last name",
            "First name",
            self.committee.id,
            {"street_1": "Test St", "city": "Testville", "state": "IL", "zip": "12345"},
        )
        self.contact_comm = create_test_committee_contact(
            "TEST COMMITTEES UNITED",
            "C12344321",
            self.committee.id,
            {"street_1": "Test St", "city": "Testville", "state": "IL", "zip": "12345"},
        )
        self.transaction = create_ie(
            self.committee,
            self.contact_1,
            "2023-01-12",
            "2023-01-15",
            "2023-01-15",
            "153.00",
            "C2012",
            self.contact_2,
        )
        self.transaction_2 = create_ie(
            self.committee,
            self.contact_1,
            "2023-01-22",
            "2023-01-25",
            "2023-01-25",
            "147.00",
            "C2012",
            self.contact_2,
        )
        self.payloads = json.load(
            open("fecfiler/transactions/fixtures/view_payloads.json")
        )
        create_schedule_b(
            "GENERAL_DISBURSEMENT",
            self.committee,
            self.contact_1,
            "2023-09-02",
            "3.00",
            "GENERAL_DISBURSEMENT",
        )

        self.ordering_filter = TransactionOrderingFilter()
        self.view = TransactionViewSet()
        self.view.request = self.get_request(
            params={
                "ordering": "memo_code",
                "report_id": self.q1_report.id,
            }
        )

        self.test_com_contact = create_test_committee_contact(
            "test-com-name1",
            "C00000000",
            self.committee.id,
            {
                "street_1": "test_sa1",
                "street_2": "test_sa2",
                "city": "test_c1",
                "state": "AL",
                "zip": "12345",
                "telephone": "555-555-5555",
                "country": "USA",
            },
        )
        self.test_org_contact = create_test_organization_contact(
            "test-org-name1",
            self.committee.id,
            {
                "street_1": "test_sa1",
                "street_2": "test_sa2",
                "city": "test_c1",
                "state": "AL",
                "zip": "12345",
                "telephone": "555-555-5555",
                "country": "USA",
            },
        )
        self.test_ind_contact = create_test_individual_contact(
            "test_ln1",
            "test_fn1",
            self.committee.id,
        )

        self.mock_request = Request(HttpRequest())
        self.mock_request.user = self.user
        self.mock_request.session = {
            "committee_uuid": str(self.committee.id),
            "committee_id": str(self.committee.committee_id),
        }

        self.transaction_serializer = TransactionSerializer(
            context={"request": self.mock_request},
        )

        self.election_cycle_aggregate_test_committee_1 = CommitteeAccount.objects.create(
            committee_id="C00000003"
        )
        self.election_cycle_aggregate_test_contact_1 = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name="test_last_name",
            first_name="test_first_name",
            committee_account_id=self.election_cycle_aggregate_test_committee_1.id,
        )
        self.election_cycle_aggregate_ind_receipt_payload = {
            "form_type": "SA11AI",
            "transaction_type_identifier": "INDIVIDUAL_RECEIPT",
            "aggregation_group": "GENERAL",
            "schema_name": "INDIVIDUAL_RECEIPT",
            "fields_to_validate": [
                "form_type",
                "transaction_type_identifier",
                "entity_type",
                "contributor_last_name",
                "contributor_first_name",
                "contributor_middle_name",
                "contributor_prefix",
                "contributor_suffix",
                "contributor_street_1",
                "contributor_street_2",
                "contributor_city",
                "contributor_state",
                "contributor_zip",
                "contribution_date",
                "contribution_amount",
                "contribution_aggregate",
                "aggregation_group",
                "contribution_purpose_descrip",
                "contributor_employer",
                "contributor_occupation",
                "memo_code",
                "memo_text_description",
            ],
            "children": [],
            "contact_1_id": self.election_cycle_aggregate_test_contact_1.id,
            "entity_type": "IND",
            "contributor_last_name": "test_ln1",
            "contributor_first_name": "test_fn1",
            "contributor_street_1": "test_sa1",
            "contributor_city": "test_c1",
            "contributor_state": "AL",
            "contributor_zip": "12345",
            "contribution_purpose_descrip": "test_description",
            "contributor_employer": "test_e1",
            "contributor_occupation": "test_o1",
            "schedule_id": "A",
        }

    def create_trans_from_data(self, receipt_data):
        create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            receipt_data["date"],
            receipt_data["amount"],
            group=receipt_data["group"],
            report=self.q1_report,
            memo_code=receipt_data["memo"],
        )

    def post_request(self, payload, params={}):
        request = self.build_viewset_post_request(
            "/api/v1/transactions", json.dumps(payload, default=str)
        )
        request.data = deepcopy(payload)
        request.query_params = params
        return request

    def put_request(self, payload, params={}):
        request = self.build_viewset_put_request(
            "/api/v1/transactions", json.dumps(payload, default=str)
        )
        request.data = deepcopy(payload)
        request.query_params = params
        return request

    def delete_request(self, path="api/v1/transactions", params={}):
        request = self.build_viewset_delete_request(path)
        request.query_params = params
        request.data = {}
        return request

    def get_request(self, path="api/v1/transactions", params={}):
        request = self.build_viewset_get_request(path)
        request.query_params = params
        request.data = {}
        return request

    def xtest_save_transaction_pair(self):
        payload = self.payloads["IN_KIND"]
        payload["report_ids"] = [str(self.q1_report.id)]
        payload["children"][0]["report_ids"] = [str(self.q1_report.id)]
        request = self.post_request(payload)
        transaction = TransactionViewSet().save_transaction(request.data, request)
        self.assertEqual("John", transaction.contact_1.first_name)
        self.assertEqual("Smith", transaction.contact_1.last_name)

    def xtest_update(self):
        updated_payload = deepcopy(self.payloads["IN_KIND"])
        updated_payload["report_ids"] = [str(self.q1_report.id)]
        updated_payload["children"][0]["report_ids"] = [str(self.q1_report.id)]
        request = self.post_request(updated_payload)
        transaction = TransactionViewSet().save_transaction(request.data, request)
        updated_payload = deepcopy(updated_payload)
        updated_payload["id"] = str(transaction.id)
        updated_payload["contribution_amount"] = 999
        updated_payload["children"][0]["id"] = str(transaction.children[0].id)
        updated_payload["children"][0]["expenditure_amount"] = 999
        response = self.send_viewset_put_request(
            f"api/v1/transactions/{transaction.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=transaction.id,
            committee=self.committee,
        )

        updated_transaction = Transaction.objects.get(pk=response.data)
        self.assertEqual(updated_transaction.schedule_a.contribution_amount, 999)
        self.assertEqual(
            updated_transaction.children[0].schedule_b.expenditure_amount, 999
        )

    def xtest_update_with_malicious_id_change(self):
        original_payload = deepcopy(self.payloads["INDIVIDUAL_RECEIPT"])
        original_payload["report_ids"] = [str(self.q1_report.id)]
        request = self.post_request(original_payload)

        transaction = TransactionViewSet().save_transaction(request.data, request)
        other_committee = CommitteeAccount(committee_id="C12344321")
        other_committee.save()
        other_contact = create_test_individual_contact(
            "Last", "First", other_committee.id
        )
        other_transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT", other_committee, other_contact, "2024-01-01", "22.00"
        )

        updated_payload = deepcopy(original_payload)
        updated_payload["id"] = other_transaction.id
        updated_payload["contribution_amount"] = 999
        response = self.send_viewset_put_request(
            f"api/v1/transactions/{transaction.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=transaction.id,
            committee=self.committee,
        )

        other_transaction.refresh_from_db()
        self.assertEqual(other_transaction.committee_account, other_committee)
        self.assertEqual(response.status_code, 400)

    def xtest_update_with_memo_text_of_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000001")
        payload = deepcopy(self.payloads["IN_KIND"])
        payload["memo_text"] = {
            "fields_to_validate": ["rec_type", "report_id", "text4000"],
            "text4000": "test memo",
            "report_id": str(self.q1_report.id),
            "rec_type": "TEXT",
        }
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )
        transaction = Transaction.objects.get(pk=response.data)
        self.assertEqual(transaction.committee_account_id, self.committee.id)
        updated_payload = deepcopy(self.payloads["IN_KIND"])
        updated_payload["memo_text_id"] = transaction.memo_text.id
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            updated_payload,
            TransactionViewSet,
            "create",
            committee=other_committee,
        )
        self.assertEqual(response.status_code, 400)

    def xtest_create_transaction_with_child_from_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000001")
        other_report = create_form3x(other_committee, "2024-01-01", "2024-02-01", {})

        other_payload = deepcopy(self.payloads["IN_KIND"])
        other_payload["report_ids"] = [str(other_report.id)]
        other_payload["children"][0]["report_ids"] = [str(other_report.id)]
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            other_payload,
            TransactionViewSet,
            "create",
            committee=other_committee,
        )
        self.assertEqual(response.status_code, 200)

        foreign_child_id = str(Transaction.objects.get(pk=response.data).children[0].id)

        payload = deepcopy(self.payloads["IN_KIND"])
        payload["report_ids"] = [str(self.q1_report.id)]
        payload["children"] = [foreign_child_id]

        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 400)

    def xtest_update_transaction_with_child_from_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000002")
        other_report = create_form3x(other_committee, "2024-01-01", "2024-02-01", {})

        other_payload = deepcopy(self.payloads["IN_KIND"])
        other_payload["report_ids"] = [str(other_report.id)]
        other_payload["children"][0]["report_ids"] = [str(other_report.id)]
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            other_payload,
            TransactionViewSet,
            "create",
            committee=other_committee,
        )
        self.assertEqual(response.status_code, 200)

        foreign_child_id = str(Transaction.objects.get(pk=response.data).children[0].id)

        payload = deepcopy(self.payloads["IN_KIND"])
        payload["report_ids"] = [str(self.q1_report.id)]
        payload["children"][0]["report_ids"] = [str(self.q1_report.id)]
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 200)

        transaction = Transaction.objects.get(pk=response.data)

        updated_payload = deepcopy(self.payloads["IN_KIND"])
        updated_payload["id"] = str(transaction.id)
        updated_payload["report_ids"] = [str(self.q1_report.id)]
        updated_payload["children"] = [foreign_child_id]

        response = self.send_viewset_put_request(
            f"/api/v1/transactions/{transaction.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=transaction.id,
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 400)

    def xtest_create_transaction_with_loan_from_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000003")
        other_report = create_form3x(other_committee, "2024-01-01", "2024-02-01", {})
        other_contact = create_test_individual_contact(
            "other last name",
            "Other first name",
            other_committee.id,
        )
        foreign_loan = create_loan(
            other_committee,
            other_contact,
            "6000.00",
            "2025-12-31",
            "6%",
            report=other_report,
        )

        committee_loan = create_loan(
            self.committee,
            self.contact_1,
            "1000.00",
            "2025-12-31",
            "5%",
            report=self.q1_report,
        )
        payload = self.create_loan_repayment_received_payload(
            committee_loan,
            self.q1_report,
            "2025-01-03",
            100.00,
        )
        payload["loan_id"] = str(foreign_loan.id)

        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 400)

    def xtest_update_transaction_with_loan_from_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000004")
        other_report = create_form3x(other_committee, "2024-01-01", "2024-02-01", {})
        other_contact = create_test_individual_contact(
            "other last name",
            "Other first name",
            other_committee.id,
        )
        foreign_loan = create_loan(
            other_committee,
            other_contact,
            "6000.00",
            "2025-12-31",
            "6%",
            report=other_report,
        )

        committee_loan = create_loan(
            self.committee,
            self.contact_1,
            "1000.00",
            "2025-12-31",
            "5%",
            report=self.q1_report,
        )
        payload = self.create_loan_repayment_received_payload(
            committee_loan,
            self.q1_report,
            "2025-01-03",
            100.00,
        )
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 200)

        repayment_transaction = Transaction.objects.get(pk=response.data)

        updated_payload = deepcopy(payload)
        updated_payload["id"] = str(repayment_transaction.id)
        updated_payload["loan_id"] = str(foreign_loan.id)

        response = self.send_viewset_put_request(
            f"/api/v1/transactions/{repayment_transaction.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=repayment_transaction.id,
            committee=self.committee,
        )
        self.assertEqual(response.status_code, 400)

        repayment_transaction.refresh_from_db()
        self.assertEqual(repayment_transaction.loan_id, committee_loan.id)

    def xtest_get_queryset(self):
        for i in range(8):
            create_schedule_a(
                "INDIVIDUAL_RECEIPT",
                self.committee,
                self.contact_1,
                "2023-01-01",
                str((i + 1) * 10),
                "GENERAL",
            )

        for i in range(2):
            create_loan(
                self.committee, self.contact_1, Decimal((i + 1) * 10), "2023-09-20", "2.0"
            )

        view_set = TransactionViewSet()
        view_set.request = self.post_request({}, {"schedules": "A,B,C,C2,D,E"})
        self.assertEqual(view_set.get_queryset().count(), 13)
        view_set.request = self.post_request({}, {"schedules": "A,B,D,E"})
        self.assertEqual(view_set.get_queryset().count(), 11)
        view_set.request = self.post_request({}, {"schedules": ""})
        self.assertEqual(view_set.get_queryset().count(), 13)

    def xtest_get_previous_entity(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request({}, {"contact_1_id": str(self.contact_1.id)})
        view_set.action = "previous_transaction_by_entity"

        # leave out required params
        response = view_set.previous_transaction_by_entity(view_set.request)
        self.assertEqual(response.status_code, 400)

        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "contact_1_id": str(self.contact_1.id),
                    "date": "2024-09-20",
                    "aggregation_group": "GENERAL_DISBURSEMENT",
                },
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["aggregate"], 0)

    def xtest_get_previous_entity_same_day(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request({}, {"contact_1_id": str(self.contact_1.id)})
        view_set.action = "previous_transaction_by_entity"

        first_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "153.00",
        )

        second_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "47.00",
        )

        first_transaction.refresh_from_db()
        self.assertGreater(second_transaction.created, first_transaction.created)
        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "transaction_id": str(second_transaction.id),
                    "contact_1_id": str(self.contact_3.id),
                    "date": "2023-01-12",
                    "aggregation_group": "GENERAL",
                },
            )
        )
        self.assertEqual(response.data["aggregate"], first_transaction.aggregate)

        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "transaction_id": first_transaction.id,
                    "contact_1_id": str(self.contact_3.id),
                    "date": "2023-01-12",
                    "aggregation_group": "GENERAL",
                },
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["aggregate"], 0)

    def xtest_get_entity_date_leapfrogging(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request({}, {"contact_1_id": str(self.contact_1.id)})
        view_set.action = "previous_transaction_by_entity"

        first_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "153.00",
            report=self.q1_report,
        )

        second_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "47.00",
            report=self.q1_report,
        )

        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "transaction_id": first_transaction.id,
                    "contact_1_id": str(self.contact_3.id),
                    "date": "2023-01-15",
                    "aggregation_group": "GENERAL",
                },
            )
        )
        self.assertEqual(
            response.data["aggregate"],
            Decimal(second_transaction.schedule_a.contribution_amount),
        )

        transaction_data = {
            **self.transaction_serializer.to_representation(first_transaction),
            **{
                "contribution_date": "2023-01-15",
                "schedule_id": "A",
                "schema_name": "INDIVIDUAL_RECEIPT",
                "transaction_type_identifier": "INDIVIDUAL_RECEIPT",
                "report_ids": [str(self.q1_report.id)],
            },
        }

        view_set.save_transaction(transaction_data, view_set.request)

        saved_transaction = view_set.get_queryset().get(id=first_transaction.id)
        self.assertEqual(str(saved_transaction.aggregate), "200.00")

    def xtest_get_entity_date_leapfrogging_and_contact_change(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request({}, {"contact_1_id": str(self.contact_1.id)})

        first_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "153.00",
            report=self.q1_report,
        )

        second_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-15",
            "47.00",
            report=self.q1_report,
        )

        third_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_2,
            "2023-01-20",
            "25.00",
            report=self.q1_report,
        )

        first_transaction.contact_1 = self.contact_2

        transaction_data = {
            **self.transaction_serializer.to_representation(first_transaction),
            **{
                "contribution_date": "2023-01-18",
                "schedule_id": "A",
                "schema_name": "INDIVIDUAL_RECEIPT",
                "transaction_type_identifier": "INDIVIDUAL_RECEIPT",
                "contributor_street_1": "Test",
                "contributor_city": "Testville",
                "contributor_state": "IL",
                "contributor_zip": "12345",
                "report_ids": [str(self.q1_report.id)],
            },
        }

        view_set.save_transaction(transaction_data, view_set.request)

        first_transaction.refresh_from_db()
        second_transaction.refresh_from_db()
        third_transaction.refresh_from_db()

        self.assertEqual(str(first_transaction.aggregate), "153.00")
        self.assertEqual(str(second_transaction.aggregate), "47.00")
        self.assertEqual(str(third_transaction.aggregate), "178.00")

    def xtest_get_entity_move_date_backwards(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request({}, {"contact_1_id": str(self.contact_1.id)})
        view_set.action = "previous_transaction_by_entity"

        first_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-12",
            "153.00",
            report=self.q1_report,
        )

        second_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-15",
            "47.00",
            report=self.q1_report,
        )

        third_transaction = create_schedule_a(
            "IND",
            self.committee,
            self.contact_3,
            "2023-01-18",
            "25.00",
            report=self.q1_report,
        )

        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "transaction_id": first_transaction.id,
                    "contact_1_id": str(self.contact_3.id),
                    "date": "2023-01-15",
                    "aggregation_group": "GENERAL",
                },
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["aggregate"], 0)

        transaction_data = {
            **self.transaction_serializer.to_representation(third_transaction),
            **{
                "contribution_date": "2023-01-10",
                "schedule_id": "A",
                "schema_name": "INDIVIDUAL_RECEIPT",
                "transaction_type_identifier": "INDIVIDUAL_RECEIPT",
                "report_ids": [str(self.q1_report.id)],
            },
        }

        view_set.save_transaction(transaction_data, view_set.request)

        saved_transaction = view_set.get_queryset().get(id=first_transaction.id)
        self.assertEqual(saved_transaction.aggregate, 178.00)
        response = view_set.previous_transaction_by_entity(
            self.post_request(
                {},
                {
                    "transaction_id": first_transaction.id,
                    "contact_1_id": str(self.contact_3.id),
                    "date": "2023-01-15",
                    "aggregation_group": "GENERAL",
                },
            )
        )
        self.assertEqual(response.data["aggregate"], 25.00)

        first_transaction.refresh_from_db()
        second_transaction.refresh_from_db()
        third_transaction.refresh_from_db()

        self.assertEqual(first_transaction.aggregate, 178.00)
        self.assertEqual(second_transaction.aggregate, 225.00)
        self.assertEqual(third_transaction.aggregate, 25.00)

    def xtest_get_previous_election(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request(
            {},
            {
                "date": "2023-09-20",
                "aggregation_group": "INDEPENDENT_EXPENDITURE",
                "election_code": "C2012",
                "candidate_office": "S",
            },
        )
        view_set.action = "previous_transaction_by_election"

        # leave out required params
        response = view_set.previous_transaction_by_election(view_set.request)
        self.assertEqual(response.status_code, 400)
        view_set.request = self.post_request(
            {},
            {
                "date": "2023-09-20",
                "aggregation_group": "INDEPENDENT_EXPENDITURE",
                "election_code": "C2012",
                "candidate_office": "H",
                "candidate_state": "AK",
            },
        )
        # leave out required params
        response = view_set.previous_transaction_by_election(view_set.request)
        self.assertEqual(response.status_code, 400)

        view_set.request = self.post_request(
            {},
            {
                "date": "2023-10-31",
                "aggregation_group": "INDEPENDENT_EXPENDITURE",
                "election_code": "C2012",
                "candidate_office": "S",
                "candidate_state": "AK",
                "candidate_district": "01",
            },
        )
        response = view_set.previous_transaction_by_election(view_set.request)
        aggregation_amounts = response.data

        self.assertEqual(
            aggregation_amounts.get("calendar_ytd_per_election_office"), 300.00
        )

    def xtest_get_previous_election_leapfrogging(self):
        view_set = TransactionViewSet()
        view_set.format_kwarg = {}

        view_set.request = self.post_request(
            {},
            {
                "transaction_id": self.transaction.id,
                "date": "2023-10-31",
                "aggregation_group": "INDEPENDENT_EXPENDITURE",
                "election_code": "C2012",
                "candidate_office": "S",
                "candidate_state": "AK",
                "candidate_district": "01",
            },
        )
        view_set.action = "previous_transaction_by_election"

        response = view_set.previous_transaction_by_election(view_set.request)
        aggregation_amounts = response.data

        self.assertEqual(
            aggregation_amounts.get("calendar_ytd_per_election_office"), 147.00
        )

    def xtest_inherited_election_aggregate(self):
        response = self.send_viewset_get_request(
            f"/api/v1/transactions/{self.transaction.id}/",
            TransactionViewSet,
            "retrieve",
            pk=str(self.transaction.id),
        )
        transaction = response.data
        logger.debug(transaction)
        self.assertEqual(
            transaction.get("calendar_ytd_per_election_office"), Decimal("153.00")
        )

    def xtest_reatt_redes_multisave_transactions(self):
        txn1 = deepcopy(self.payloads["IN_KIND"])
        txn1["contributor_last_name"] = "one"
        txn1["report_ids"] = [str(self.q1_report.id)]
        txn1["children"][0]["report_ids"] = [str(self.q1_report.id)]
        txn2 = deepcopy(self.payloads["IN_KIND"])
        txn2["contributor_last_name"] = "two"
        txn2["report_ids"] = [str(self.q1_report.id)]
        txn3 = deepcopy(self.payloads["IN_KIND"])
        txn3["contributor_last_name"] = "three"
        txn3["report_ids"] = [str(self.q1_report.id)]
        txn3["children"][0]["report_ids"] = [str(self.q1_report.id)]
        txn2["children"] = [txn3]
        payload = [txn1, txn2]

        view_set = TransactionViewSet()
        response = view_set.save_reatt_redes_transactions(self.post_request(payload))
        transactions = response.data
        self.assertEqual(len(transactions), 2)

    def xtest_add_transaction_to_report(self):
        report_id = str(self.q1_report.id)
        transaction_id = str(self.transaction.id)

        payload = {"transaction_id": transaction_id, "report_id": report_id}
        view_set = TransactionViewSet()
        response = view_set.add_transaction_to_report(self.post_request(payload))

        expected_data = f"Transaction(s) added to report: [UUID('{transaction_id}')]"
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, expected_data)

        # Verify that the report is added to the transaction
        transaction = Transaction.objects.get(id=transaction_id)
        self.assertEqual(transaction.reports.count(), 1)
        self.assertEqual(str(transaction.reports.first().id), report_id)

        # Verify that the report has the transaction
        report = Report.objects.get(id=report_id)
        transaction_ids = [str(t.id) for t in report.transactions.all()]
        self.assertIn(transaction_id, transaction_ids)

        # Verify response when no transaction id provided
        payload["transaction_id"] = None
        response = view_set.add_transaction_to_report(self.post_request(payload))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, "No transaction matching id provided")

        # Verify response when non existing report id provided
        payload["transaction_id"] = str(self.transaction.id)
        payload["report_id"] = "474a1a10-da68-4d71-9a11-cccccccccccc"
        response = view_set.add_transaction_to_report(self.post_request(payload))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, "No report matching id provided")

    def xtest_add_transaction_family_to_report_from_parent(self):
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.contact_1,
            "2024-01-01",
            amount="500.00",
            itemized=True,
            report=self.q1_report,
        )
        jf_transfer.save()

        partnership_jf_transfer_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.contact_1,
            "2024-01-02",
            amount="50.00",
            itemized=True,
            report=self.q1_report,
        )
        partnership_jf_transfer_memo.parent_transaction = jf_transfer
        partnership_jf_transfer_memo.save()

        transaction_id = str(jf_transfer.id)
        report_id = str(self.q2_report.id)
        payload = {"transaction_id": transaction_id, "report_id": report_id}
        view_set = TransactionViewSet()
        view_set.add_transaction_to_report(self.post_request(payload))

        self.assertIn(self.q2_report, jf_transfer.reports.all())
        self.assertIn(self.q2_report, partnership_jf_transfer_memo.reports.all())

    def xtest_add_transaction_family_to_report_from_child(self):
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.contact_1,
            "2024-01-01",
            amount="500.00",
            itemized=True,
            report=self.q1_report,
        )
        jf_transfer.save()

        partnership_jf_transfer_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.contact_1,
            "2024-01-02",
            amount="50.00",
            itemized=True,
            report=self.q1_report,
        )
        partnership_jf_transfer_memo.parent_transaction = jf_transfer
        partnership_jf_transfer_memo.save()

        transaction_id = str(partnership_jf_transfer_memo.id)
        report_id = str(self.q2_report.id)
        payload = {"transaction_id": transaction_id, "report_id": report_id}
        view_set = TransactionViewSet()
        view_set.add_transaction_to_report(self.post_request(payload))

        self.assertIn(self.q2_report, jf_transfer.reports.all())
        self.assertIn(self.q2_report, partnership_jf_transfer_memo.reports.all())

    def xtest_remove_transaction_from_report(self):
        report_id = str(self.q1_report.id)
        transaction_id = str(self.transaction.id)

        payload = {"transaction_id": transaction_id, "report_id": report_id}
        view_set = TransactionViewSet()
        response = view_set.remove_transaction_from_report(self.post_request(payload))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, "Transaction removed from report")

        # Verify that the report is added to the transaction
        transaction = Transaction.objects.get(id=transaction_id)
        self.assertEqual(transaction.reports.count(), 0)

        # Verify that the report does not have the transaction
        report = Report.objects.get(id=report_id)
        transaction_ids = [str(t.id) for t in report.transactions.all()]
        self.assertNotIn(str(transaction_id), transaction_ids)

        # Verify response when no transaction id provided
        payload["transaction_id"] = None
        response = view_set.remove_transaction_from_report(self.post_request(payload))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, "No transaction matching id provided")

        # Verify response when non existing report id provided
        payload["transaction_id"] = str(self.transaction.id)
        payload["report_id"] = "474a1a10-da68-4d71-9a11-cccccccccccc"
        response = view_set.remove_transaction_from_report(self.post_request(payload))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, "No report matching id provided")

    def xtest_save_debt(self):
        payload = self.payloads["DEBT"]
        payload["report_ids"] = [str(self.q1_report.id)]
        view_set = TransactionViewSet()
        response = view_set.create(self.post_request(payload))
        report_coverage_from_date = self.q1_report.coverage_from_date
        debt_id = response.data
        self.assertEqual(response.status_code, 200)
        debt = Transaction.objects.get(id=debt_id)
        self.assertEqual(
            debt.schedule_d.report_coverage_from_date.strftime("%Y-%m-%d"),
            report_coverage_from_date,
        )

    def xtest_sorting_memo_code(self):
        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "123.45", "group": "GENERAL", "memo": False},
            {"date": "2024-01-01", "amount": "100.00", "group": "GENERAL", "memo": None},
            {"date": "2024-01-02", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-03", "amount": "100.00", "group": "OTHER", "memo": True},
        ]
        for receipt_data in indiviual_receipt_data:
            self.create_trans_from_data(receipt_data)

        transactions = Transaction.objects.filter(committee_account_id=self.committee.id)
        memos_sorted = transactions.order_by("memo_code")

        ordered_queryset = self.ordering_filter.filter_queryset(
            self.view.request, transactions, self.view
        )
        self.assertEqual(ordered_queryset.first().id, memos_sorted.first().id)

    def xtest_sorting_memo_code_inverted(self):
        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "123.45", "group": "GENERAL", "memo": False},
            {"date": "2024-01-01", "amount": "100.00", "group": "GENERAL", "memo": None},
            {"date": "2024-01-02", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-03", "amount": "100.00", "group": "OTHER", "memo": True},
        ]
        for receipt_data in indiviual_receipt_data:
            self.create_trans_from_data(receipt_data)
        self.view.request.query_params["ordering"] = "-memo_code"

        transactions = self.view.get_queryset().filter(
            committee_account_id=self.committee.id
        )
        memos_inverted = transactions.order_by("-memo_code")

        ordered_queryset = self.ordering_filter.filter_queryset(
            self.view.request, transactions, self.view
        )
        self.assertEqual(ordered_queryset.first().id, memos_inverted.first().id)

    def xtest_sorting_memos_only_true(self):
        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "123.45", "group": "GENERAL", "memo": True},
            {"date": "2024-01-01", "amount": "100.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-02", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-03", "amount": "100.00", "group": "OTHER", "memo": True},
        ]
        for receipt_data in indiviual_receipt_data:
            self.create_trans_from_data(receipt_data)
        self.view.request.query_params["ordering"] = "-memo_code"

        transactions = self.view.get_queryset().filter(
            committee_account_id=self.committee.id
        )
        memos_sorted = transactions.order_by("memo_code")

        parsed_ordering = self.ordering_filter.get_ordering(
            self.view.request, transactions, self.view
        )
        self.assertListEqual(parsed_ordering, ["memo_code"])

        ordered_queryset = self.ordering_filter.filter_queryset(
            self.view.request, transactions, self.view
        )
        self.assertEqual(ordered_queryset.first().id, memos_sorted.first().id)

    def xtest_multi_sorting(self):
        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-01", "amount": "300.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-02", "amount": "100.00", "group": "GENERAL", "memo": False},
            {"date": "2024-01-03", "amount": "400.00", "group": "OTHER", "memo": False},
        ]
        for receipt_data in indiviual_receipt_data:
            self.create_trans_from_data(receipt_data)

        transactions = self.view.get_queryset().filter(
            committee_account_id=self.committee.id
        )
        self.view.request.query_params["ordering"] = "memo_code, amount"
        memos_sorted = transactions.order_by("memo_code", "amount")

        ordered_queryset = self.ordering_filter.filter_queryset(
            self.view.request, transactions, self.view
        )
        self.assertEqual(ordered_queryset.count(), len(indiviual_receipt_data))
        for i in range(ordered_queryset.count()):
            self.assertEqual(ordered_queryset[i].id, memos_sorted[i].id)

    def xtest_list_unassociated(self):
        Transaction.objects.filter(committee_account=self.committee).delete()

        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-01", "amount": "300.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-02", "amount": "100.00", "group": "GENERAL", "memo": False},
            {"date": "2024-01-03", "amount": "400.00", "group": "OTHER", "memo": False},
        ]
        for receipt_data in indiviual_receipt_data:
            create_schedule_a(
                "INDIVIDUAL_RECEIPT",
                self.committee,
                self.contact_1,
                receipt_data["date"],
                receipt_data["amount"],
                group=receipt_data["group"],
                report=None,
                memo_code=receipt_data["memo"],
            )

        create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-01-02",
            Decimal("250.00"),
            report=None,
        )

        create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            "2024-01-05",
            "500.00",
            group="OTHER",
            report=self.q1_report,
            memo_code=False,
        )

        request = self.get_request(
            "api/v1/transactions/list/unassociated",
            {
                "page": 1,
                "ordering": "amount",
                "page_size": 2,
            },
        )

        self.view.request = request
        self.view.action = "list"
        self.view.format_kwarg = None

        response = self.view.list_unassociated_transactions(request)

        transactions = response.data["results"]
        self.assertEqual(response.data["count"], 5)
        self.assertEqual(len(transactions), 2)
        self.assertEqual(transactions[0]["amount"], "100.00")

    def xtest_list_unassociated_non_paginated(self):
        request = self.get_request(
            "api/v1/transactions/list/unassociated",
            {
                "ordering": "date",
            },
        )

        self.view.request = request
        self.view.action = "list"
        self.view.format_kwarg = None

        response = self.view.list_unassociated_transactions(request)
        self.assertEqual(response.status_code, 400)

        request = self.get_request(
            "api/v1/transactions/list/unassociated",
            {
                "ordering": "date",
                "page": None,
            },
        )

        self.view.request = request
        response = self.view.list_unassociated_transactions(request)
        self.assertEqual(response.status_code, 400)

        request = self.get_request(
            "api/v1/transactions/list/unassociated",
            {
                "ordering": "date",
                "page": 1,
            },
        )

        self.view.request = request
        response = self.view.list_unassociated_transactions(request)
        self.assertEqual(response.status_code, 200)

    def xtest_list_unassociated_by_schedule(self):
        Transaction.objects.filter(committee_account=self.committee).delete()

        indiviual_receipt_data = [
            {"date": "2023-01-01", "amount": "200.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-01", "amount": "300.00", "group": "GENERAL", "memo": True},
            {"date": "2024-01-02", "amount": "100.00", "group": "GENERAL", "memo": False},
            {"date": "2024-01-03", "amount": "400.00", "group": "OTHER", "memo": False},
        ]
        for receipt_data in indiviual_receipt_data:
            create_schedule_a(
                "INDIVIDUAL_RECEIPT",
                self.committee,
                self.contact_1,
                receipt_data["date"],
                receipt_data["amount"],
                group=receipt_data["group"],
                report=None,
                memo_code=receipt_data["memo"],
            )

        operating_expenditure_data = [
            {"date": "2023-01-01", "amount": "150.00", "memo": True},
            {"date": "2024-01-03", "amount": "250.00", "memo": False},
        ]
        for expenditure_data in operating_expenditure_data:
            create_schedule_b(
                "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
                self.committee,
                self.test_org_contact,
                expenditure_data["date"],
                expenditure_data["amount"],
                report=None,
                memo_code=expenditure_data["memo"],
            )

        request = self.get_request(
            "api/v1/transactions/list/unassociated",
            {"page": 1, "ordering": "-amount", "page_size": 5, "schedules": "B"},
        )

        self.view.request = request
        self.view.action = "list"
        self.view.format_kwarg = None

        response = self.view.list_unassociated_transactions(request)

        transactions = response.data["results"]
        self.assertEqual(response.data["count"], 2)
        self.assertEqual(len(transactions), 2)
        self.assertEqual(transactions[0]["amount"], "250.00")

    def xtest_list_committee_transactions(self):
        c1 = CommitteeAccount.objects.create(committee_id="C00000001")
        c1_q1_report = create_form3x(c1, "2024-01-01", "2024-02-01", {})
        c1_org_contact = create_test_organization_contact(
            "test-org-name1",
            c1.id,
            {
                "street_1": "test_sa1",
                "street_2": "test_sa2",
                "city": "test_c1",
                "state": "AL",
                "zip": "12345",
                "telephone": "555-555-5555",
                "country": "USA",
            },
        )
        c1_ind_contact = create_test_individual_contact(
            "test_ln1",
            "test_fn1",
            c1.id,
        )

        c1_sa = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            c1,
            c1_ind_contact,
            "2023-01-01",
            "500.00",
            group="OTHER",
            report=c1_q1_report,
            memo_code=False,
        )

        c1_sb = create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            c1,
            c1_org_contact,
            "2023-01-02",
            Decimal("250.00"),
            report=c1_q1_report,
        )

        c2 = CommitteeAccount.objects.create(committee_id="C00000002")
        c2_q1_report = create_form3x(c2, "2024-01-01", "2024-02-01", {})
        c2_ind_contact = create_test_individual_contact(
            "test_ln2",
            "test_fn2",
            c2.id,
        )

        c2_sa = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            c2,
            c2_ind_contact,
            "2023-01-01",
            "500.00",
            group="OTHER",
            report=c2_q1_report,
            memo_code=False,
        )

        c1_response = self.send_viewset_get_request(
            "/api/v1/transactions/",
            TransactionViewSet,
            "list",
            committee=c1,
        )
        self.assertEqual(c1_response.status_code, 200)
        c1_response_results = c1_response.data["results"]

        c2_response = self.send_viewset_get_request(
            "/api/v1/transactions/",
            TransactionViewSet,
            "list",
            committee=c2,
        )
        self.assertEqual(c2_response.status_code, 200)
        c2_response_results = c2_response.data["results"]

        self.assertEqual(len(c1_response_results), 2)
        for transaction in c1_response_results:
            self.assertIn(transaction["id"], [str(c1_sa.id), str(c1_sb.id)])

        self.assertEqual(len(c2_response_results), 1)
        for transaction in c2_response_results:
            self.assertIn(transaction["id"], [str(c2_sa.id)])

    def xtest_crud_committee_transactions(self):
        c1 = CommitteeAccount.objects.create(committee_id="C00000001")
        c1_q1_report = create_form3x(c1, "2024-01-01", "2024-02-01", {})
        c1_ind_contact = create_test_individual_contact(
            "test_ln1",
            "test_fn1",
            c1.id,
        )

        c2 = CommitteeAccount.objects.create(committee_id="C00000002")

        ind_receipt_payload = {
            "schedule_id": "A",
            "form_type": "SA11AI",
            "contribution_date": "2023-01-01",
            "schema_name": "INDIVIDUAL_RECEIPT",
            "transaction_type_identifier": "INDIVIDUAL_RECEIPT",
            "aggregation_group": "GENERAL",
            "contribution_amount": "100",
            "contact_1_id": str(c1_ind_contact.id),
            "report_ids": [str(c1_q1_report.id)],
            "fields_to_validate": [
                "schedule_id",
                "form_type",
                "schema_name",
                "transaction_type_identifier",
                "contribution_amount",
                "parent_id",
                "contact_1_id",
            ],
        }

        # CREATE

        c2_post_response = self.send_viewset_post_request(
            "api/v1/transactions/",
            ind_receipt_payload,
            TransactionViewSet,
            "create",
            committee=c2,
        )
        self.assertEqual(c2_post_response.status_code, 400)

        c1_post_response = self.send_viewset_post_request(
            "api/v1/transactions/",
            ind_receipt_payload,
            TransactionViewSet,
            "create",
            committee=c1,
        )
        self.assertEqual(c1_post_response.status_code, 200)

        # READ

        c2_get_response = self.send_viewset_get_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            TransactionViewSet,
            "retrieve",
            pk=c1_post_response.data,
            committee=c2,
        )
        self.assertEqual(c2_get_response.status_code, 404)

        c1_get_response = self.send_viewset_get_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            TransactionViewSet,
            "retrieve",
            pk=c1_post_response.data,
            committee=c1,
        )
        self.assertEqual(c1_get_response.status_code, 200)

        # UPDATE

        c2_put_response = self.send_viewset_put_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            ind_receipt_payload | {"id": c1_post_response.data},
            TransactionViewSet,
            "update",
            pk=c1_post_response.data,
            committee=c2,
        )
        self.assertEqual(c2_put_response.status_code, 404)

        c1_put_response = self.send_viewset_put_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            ind_receipt_payload,
            TransactionViewSet,
            "update",
            pk=c1_post_response.data,
            committee=c1,
        )
        self.assertEqual(c1_put_response.status_code, 200)

        # DELETE

        c2_delete_response = self.send_viewset_delete_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            TransactionViewSet,
            "destroy",
            pk=c1_post_response.data,
            committee=c2,
        )
        self.assertEqual(c2_delete_response.status_code, 404)

        c1_delete_response = self.send_viewset_delete_request(
            f"api/v1/transactions/{c1_post_response.data}/",
            TransactionViewSet,
            "destroy",
            pk=c1_post_response.data,
            committee=c1,
        )
        self.assertEqual(c1_delete_response.status_code, 204)

    def xtest_destroy(self):
        response = self.send_viewset_delete_request(
            f"api/v1/transactions/{self.transaction.id}/",
            TransactionViewSet,
            "destroy",
            pk=self.transaction.id,
        )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Transaction.objects.filter(pk=self.transaction.pk).exists())

    def xtest_destroy_with_dependent_parent(self):
        jf_transfer = create_schedule_a(
            "JOINT_FUNDRAISING_TRANSFER",
            self.committee,
            self.contact_1,
            "2020-01-01",
            "100",
        )
        partnership_memo = create_schedule_a(
            "PARTNERSHIP_JF_TRANSFER_MEMO",
            self.committee,
            self.contact_1,
            "2023-01-01",
            "100",
            parent_id=jf_transfer.id,
        )
        partnership_memo.schedule_a.contribution_purpose_descrip = (
            "JF Memo: (See Partnership Attribution(s) below)"
        )
        partnership_memo.schedule_a.save()
        partnership_attribution_memo = create_schedule_a(
            "PARTNERSHIP_ATTRIBUTION_JF_TRANSFER_MEMO",
            self.committee,
            self.contact_1,
            "2023-01-01",
            "100",
            parent_id=partnership_memo.id,
        )
        response = self.send_viewset_get_request(
            f"api/v1/transactions/{partnership_memo.id}/",
            TransactionViewSet,
            "retrieve",
            pk=partnership_memo.id,
        )
        self.assertEqual(
            response.data["contribution_purpose_descrip"],
            "JF Memo: (See Partnership Attribution(s) below)",
        )

        # If we delete the attribution memo, the parent memo should be updated
        response = self.send_viewset_delete_request(
            f"api/v1/transactions/{partnership_attribution_memo.id}/",
            TransactionViewSet,
            "destroy",
            pk=partnership_attribution_memo.id,
        )
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

        response = self.send_viewset_get_request(
            f"api/v1/transactions/{partnership_memo.id}/",
            TransactionViewSet,
            "retrieve",
            pk=partnership_memo.id,
        )
        self.assertEqual(
            response.data["contribution_purpose_descrip"],
            "JF Memo: (Partnership attributions do not meet itemization threshold)",
        )

    def xtest_update_itemization_status_on_child(self):
        """if a partnership receipt has no itemized attributions,
        the contribution_purpose_descrip should be updated to reflect that
        """
        partnership_receipt = create_schedule_a(
            "PARTNERSHIP_RECEIPT",
            self.committee,
            self.contact_1,
            "2023-01-01",
            "1000",
            report=self.q1_report,
        )

        partnership_attribution_payload = {
            "schedule_id": "A",
            "form_type": "SA11AI",
            "contribution_date": "2022-01-01",
            "schema_name": "PARTNERSHIP_ATTRIBUTION",
            "transaction_type_identifier": "PARTNERSHIP_ATTRIBUTION",
            "aggregation_group": "GENERAL",
            "parent_transaction_id": partnership_receipt.id,
            "contribution_amount": "1",
            "contact_1_id": str(self.contact_1.id),
            "report_ids": [self.q1_report.id],
            "fields_to_validate": [
                "schedule_id",
                "form_type",
                "schema_name",
                "transaction_type_identifier",
                "contribution_amount",
                "parent_id",
                "contact_1_id",
            ],
        }
        partnership_attribution_response = self.send_viewset_post_request(
            "api/v1/transactions/",
            partnership_attribution_payload,
            TransactionViewSet,
            "create",
        )
        self.assertEqual(partnership_attribution_response.status_code, 200)

        partnership_receipt_response = self.send_viewset_get_request(
            f"api/v1/transactions/{partnership_receipt.id}/",
            TransactionViewSet,
            "retrieve",
            pk=partnership_receipt.id,
        )
        self.assertEqual(
            partnership_receipt_response.data["contribution_purpose_descrip"],
            "(Partnership attributions do not meet itemization threshold)",
        )

        partnership_attribution_payload["contribution_amount"] = "1000"
        self.send_viewset_put_request(
            f"api/v1/transactions/{partnership_attribution_response.data}/",
            partnership_attribution_payload,
            TransactionViewSet,
            "update",
            pk=partnership_attribution_response.data,
        )
        partnership_receipt.refresh_from_db()
        self.assertEqual(
            partnership_receipt.schedule_a.contribution_purpose_descrip,
            "(See Partnership Attribution(s) below)",
        )

    def xtest_transaction_lookup_no_committee_activated(self):
        # User is authenticated but hasn't activated a committee
        super().set_default_committee(None)
        response = self.send_viewset_get_request(
            "/api/v1/transactions/", TransactionViewSet, "list", authenticate=True
        )
        self.assertEqual(response.status_code, 403)

    def xtest_loan_repayment_on_loan_by_committee(self):
        """Loan repayments should update loan balances on the original loan
        and on carried forward copies"""
        # create original report
        q1_report = create_form3x(self.committee, "2025-01-01", "2025-03-31", {})

        # create loan
        original_loan = create_loan(
            self.committee,
            self.test_com_contact,
            "1000.00",
            "2025-12-31",
            "6%",
            loan_incurred_date="2025-01-01",
            report=q1_report,
            type="LOAN_BY_COMMITTEE",
        )

        # test calculate_loan_payment_to_date does not fail with
        # no repayments
        calculate_loan_payment_to_date(Transaction, original_loan.id)

        # carry forward to additional reports
        create_form3x(self.committee, "2025-04-01", "2025-06-30", {})
        create_form3x(self.committee, "2025-07-01", "2025-09-30", {})
        create_form3x(self.committee, "2025-10-01", "2025-12-31", {})
        create_form3x(self.committee, "2026-01-01", "2026-03-31", {})

        # create repayment
        create_schedule_a(
            "LOAN_REPAYMENT_RECEIVED",
            self.committee,
            self.test_com_contact,
            "2025-01-02",
            "100.00",
            loan_id=original_loan.id,
            report=q1_report,
        )

        # assert that loan repayments are being calculated
        annotated_copy_of_loan = Transaction.objects.get(id=original_loan.id)
        self.assertEqual(annotated_copy_of_loan.loan_payment_to_date, 100.00)
        self.assertEqual(annotated_copy_of_loan.loan_balance, 900.00)

        # make another repayment in q1
        q1_loan_repayment = self.create_loan_repayment_received_payload(
            original_loan,
            q1_report,
            "2025-01-03",
            150.00,
        )
        response = TransactionViewSet().create(self.post_request(q1_loan_repayment))
        self.assertEqual(response.status_code, 200)

        # refresh annotations
        annotated_copy_of_loan = Transaction.objects.get(id=original_loan.id)
        self.assertEqual(annotated_copy_of_loan.loan_payment_to_date, 250.00)
        self.assertEqual(annotated_copy_of_loan.loan_balance, 750.00)

        # ensure that the balance is updated appropriately on carried forward loans
        child_loans = Transaction.objects.filter(
            loan_id=original_loan.id, schedule_c__isnull=False
        )

        self.assertEqual(child_loans.count(), 4)
        for child_loan in child_loans:
            self.assertEqual(child_loan.loan_balance, 750.00)

    def xtest_delete_carried_forward_loan_on_repayment_to_orignal_loan(self):
        """Paying off a loan in the original report should delete any carried forward
        copies in future reports"""
        # create q1 and associated loan
        q1_report = create_form3x(self.committee, "2025-01-01", "2025-03-31", {})
        original_loan = create_loan(
            self.committee,
            self.test_ind_contact,
            "1000.00",
            "2025-12-31",
            "6%",
            loan_incurred_date="2025-01-01",
            report=q1_report,
        )
        create_schedule_b(
            "LOAN_REPAYMENT_MADE",
            self.committee,
            self.test_ind_contact,
            "2025-01-02",
            "100.00",
            loan_id=original_loan.id,
            report=q1_report,
        )

        # create q2 and confirm loan carry forward
        q2_report = create_form3x(self.committee, "2025-04-01", "2025-06-30", {})
        q2_carried_over_loan = Transaction.objects.filter(
            reports__id=q2_report.id, loan_id=original_loan.id
        ).get()
        self.assertEqual(q2_carried_over_loan.loan_balance, 900.00)

        # create q3 and confirm loan carry forward
        q3_report = create_form3x(self.committee, "2025-07-01", "2025-09-30", {})
        q3_carried_over_loan = Transaction.objects.filter(
            reports__id=q3_report.id, loan_id=original_loan.id
        ).get()
        self.assertEqual(q3_carried_over_loan.loan_balance, 900.00)

        # make a repayment in q1 and confirm q2 and q3 carry forward loans are deleted
        q1_loan_repayment = self.create_loan_repayment_payload(
            original_loan,
            q1_report,
            "2025-01-03",
            900.00,
        )
        response = TransactionViewSet().create(self.post_request(q1_loan_repayment))
        self.assertEqual(response.status_code, 200)

        # confirm q2 and q3 carry forward loans are deleted
        self.assertTrue(Transaction.all_objects.get(id=q2_carried_over_loan.id).deleted)
        self.assertTrue(Transaction.all_objects.get(id=q3_carried_over_loan.id).deleted)

    def xtest_delete_carried_forward_loan_on_repayment_to_carried_forward_loan(self):
        """Paying off a loan in one report should delete any carried forward
        copies in future reports"""
        # create q1 and associated loan
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )
        test_loan = create_loan(
            self.committee,
            self.test_ind_contact,
            "1000.00",
            "2025-12-31",
            "6%",
            loan_incurred_date="2025-01-01",
            report=test_q1_report_2025,
        )
        create_schedule_b(
            "LOAN_REPAYMENT_MADE",
            self.committee,
            self.test_ind_contact,
            "2025-01-02",
            "100.00",
            loan_id=test_loan.id,
            report=test_q1_report_2025,
        )

        # create q2 and confirm loan carry forward
        test_q2_report_2025 = create_form3x(
            self.committee, "2025-04-01", "2025-06-30", {}
        )
        test_q2_carried_over_loan = Transaction.objects.filter(
            reports__id=test_q2_report_2025.id, loan_id=test_loan.id
        ).get()
        self.assertEqual(test_q2_carried_over_loan.loan_balance, 900.00)

        # make repayment in q2
        create_schedule_b(
            "LOAN_REPAYMENT_MADE",
            self.committee,
            self.test_ind_contact,
            "2025-04-02",
            "150.00",
            loan_id=test_q2_carried_over_loan.id,
            report=test_q2_report_2025,
        )

        # create q3 and confirm loan carry forward
        test_q3_report_2025 = create_form3x(
            self.committee, "2025-07-01", "2025-09-30", {}
        )
        test_q3_carried_over_loan = Transaction.objects.filter(
            reports__id=test_q3_report_2025.id, loan_id=test_loan.id
        ).get()
        self.assertEqual(test_q3_carried_over_loan.loan_balance, 750.00)

        # pay off loan on q2 and confirm q3 carry foward loan deleted
        test_q2_final_loan_repayment = self.create_loan_repayment_payload(
            test_q2_carried_over_loan,
            test_q2_report_2025,
            "2025-04-03",
            750.00,
        )
        response = TransactionViewSet().create(
            self.post_request(test_q2_final_loan_repayment)
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Transaction.objects.get(pk=test_q2_carried_over_loan.id).loan_balance,
            0.00,
        )
        self.assertIsNotNone(
            Transaction.all_objects.get(pk=test_q3_carried_over_loan.id).deleted
        )
        self.assertIsNone(
            Transaction.all_objects.get(pk=test_q2_carried_over_loan.id).deleted
        )

    def xtest_delete_carried_forward_debt_on_repayment_to_orignal_debt(self):
        """Paying off a debt in the original report should delete any carried forward
        copies in future reports"""
        # create q1 and associated debt
        q1_report = create_form3x(self.committee, "2025-01-01", "2025-03-31", {})
        original_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=q1_report,
        )
        create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-01-02",
            Decimal("100.00"),
            debt_id=original_debt.id,
            report=q1_report,
        )
        process_aggregation_for_debts(original_debt)

        # create q2 and confirm debt carry forward
        q2_report = create_form3x(self.committee, "2025-04-01", "2025-06-30", {})
        q2_carried_over_debt = Transaction.objects.filter(
            reports__id=q2_report.id, debt_id=original_debt.id
        ).get()
        self.assertEqual(q2_carried_over_debt.balance_at_close, 900.00)

        # create q3 and confirm debt carry forward
        q3_report = create_form3x(self.committee, "2025-07-01", "2025-09-30", {})
        q3_carried_over_debt = Transaction.objects.filter(
            reports__id=q3_report.id, debt_id=original_debt.id
        ).get()
        self.assertEqual(q3_carried_over_debt.balance_at_close, 900.00)

        # make a repayment in q1 and confirm q2 and q3 carry forward debts are deleted
        q1_debt_repayment = self.create_debt_repayment_payload(
            original_debt,
            q1_report,
            "2025-01-03",
            900.00,
        )
        response = TransactionViewSet().create(self.post_request(q1_debt_repayment))
        self.assertEqual(response.status_code, 200)

        # confirm q2 and q3 carry forward debts are deleted
        self.assertTrue(Transaction.all_objects.get(id=q2_carried_over_debt.id).deleted)
        self.assertTrue(Transaction.all_objects.get(id=q3_carried_over_debt.id).deleted)

    def xtest_debt_aggregation_in_middle_of_chain_with_deletion(self):
        # create q1 and associated debt
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1500.00",
            report=test_q1_report_2025,
        )
        create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-01-02",
            Decimal("400.00"),
            debt_id=test_debt.id,
            report=test_q1_report_2025,
        )
        process_aggregation_for_debts(test_debt)

        # create q2 and confirm debt carry forward
        test_q2_report_2025 = create_form3x(
            self.committee, "2025-04-01", "2025-06-30", {}
        )
        test_q2_carried_over_debt = Transaction.objects.filter(
            reports__id=test_q2_report_2025.id, debt_id=test_debt.id
        ).get()
        self.assertEqual(test_q2_carried_over_debt.balance_at_close, Decimal(1100.00))

        # create q3 and confirm debt carry forward
        test_q3_report_2025 = create_form3x(
            self.committee, "2025-07-01", "2025-09-30", {}
        )
        test_q3_carried_over_debt = test_q3_report_2025.transactions.filter(
            schedule_d__isnull=False
        ).first()
        self.assertEqual(test_q3_carried_over_debt.schedule_d.balance_at_close, 1100.00)

        # make repayment in q2
        repayment = create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-04-02",
            "300.00",
            debt_id=test_q2_carried_over_debt.id,
            report=test_q2_report_2025,
        )
        process_aggregation_for_debts(test_q2_carried_over_debt)
        test_q3_carried_over_debt.refresh_from_db()
        self.assertEqual(test_q3_carried_over_debt.schedule_d.balance_at_close, 800.00)

        # Delete repayment and confirm that later debts are recalculated
        self.send_viewset_delete_request(
            f"api/v1/transactions/{repayment.id}/",
            TransactionViewSet,
            "destroy",
            pk=repayment.id,
        )
        test_q3_carried_over_debt.refresh_from_db()
        self.assertEqual(test_q3_carried_over_debt.schedule_d.balance_at_close, 1100.00)

    def xtest_delete_carried_forward_debt_on_repayment_to_carried_forward_debt(self):
        """Paying off a debt in one report should delete any carried forward
        copies in future reports"""
        # create q1 and associated debt
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1500.00",
            report=test_q1_report_2025,
        )
        create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-01-02",
            Decimal("400.00"),
            debt_id=test_debt.id,
            report=test_q1_report_2025,
        )
        process_aggregation_for_debts(test_debt)

        # create q2 and confirm debt carry forward
        test_q2_report_2025 = create_form3x(
            self.committee, "2025-04-01", "2025-06-30", {}
        )
        test_q2_carried_over_debt = Transaction.objects.filter(
            reports__id=test_q2_report_2025.id, debt_id=test_debt.id
        ).get()
        self.assertEqual(test_q2_carried_over_debt.balance_at_close, Decimal(1100.00))

        # make repayment in q2
        create_schedule_b(
            "OPERATING_EXPENDITURE_CREDIT_CARD_PAYMENT",
            self.committee,
            self.test_org_contact,
            "2025-04-02",
            "300.00",
            debt_id=test_q2_carried_over_debt.id,
            report=test_q2_report_2025,
        )
        process_aggregation_for_debts(test_q2_carried_over_debt)

        # create q3 and confirm debt carry forward
        test_q3_report_2025 = create_form3x(
            self.committee, "2025-07-01", "2025-09-30", {}
        )
        test_q3_carried_over_debt = Transaction.objects.filter(
            reports__id=test_q3_report_2025.id, debt_id=test_debt.id
        ).get()
        self.assertEqual(test_q3_carried_over_debt.balance_at_close, 800.00)

        # pay off debt on q2 and confirm q3 carry foward debt deleted
        test_q2_final_debt_repayment = self.create_debt_repayment_payload(
            test_q2_carried_over_debt,
            test_q2_report_2025,
            "2025-04-03",
            800.00,
        )
        response = TransactionViewSet().create(
            self.post_request(test_q2_final_debt_repayment)
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Transaction.objects.get(pk=test_q2_carried_over_debt.id).balance_at_close,
            0.00,
        )
        self.assertIsNotNone(
            Transaction.all_objects.get(pk=test_q3_carried_over_debt.id).deleted
        )
        self.assertIsNone(
            Transaction.all_objects.get(pk=test_q2_carried_over_debt.id).deleted
        )

    def xtest_debt_incurred_prior_aggregation(self):
        # create three reports
        test_q1_report_2026 = create_form3x(
            self.committee, "2026-01-01", "2026-03-31", {}
        )
        test_q2_report_2026 = create_form3x(
            self.committee, "2026-04-01", "2026-06-30", {}
        )
        test_q3_report_2026 = create_form3x(
            self.committee, "2026-07-01", "2026-08-31", {}
        )

        # create debt on first report
        self.assertEqual(Transaction.objects.all().count(), 3)
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=test_q1_report_2026,
        )
        self.assertEqual(Transaction.objects.all().count(), 4)

        # carry forward
        create_in_future_reports(test_debt)
        self.assertEqual(Transaction.objects.all().count(), 6)

        # get child debts
        q2_debt = Transaction.objects.filter(
            schedule_d__isnull=False,
            committee_account_id=test_debt.committee_account_id,
            reports__id=test_q2_report_2026.id,
        ).first()

        q3_debt = Transaction.objects.filter(
            schedule_d__isnull=False,
            committee_account_id=test_debt.committee_account_id,
            reports__id=test_q3_report_2026.id,
        ).first()

        self.assertIsNotNone(q2_debt)
        self.assertIsNotNone(q3_debt)

        # Set debt 2's incurred amount
        q2_debt.schedule_d.incurred_amount = 500.00
        q2_debt.schedule_d.save()

        process_aggregation_for_debts(test_debt)

        # Test assertions
        test_debt.refresh_from_db()
        q2_debt.refresh_from_db()
        q3_debt.refresh_from_db()

        # Check to make sure that schedule d id's are still unique
        self.assertEqual(test_debt.schedule_d.incurred_prior, 0.00)
        self.assertEqual(test_debt.schedule_d.incurred_amount, 1000.00)
        self.assertEqual(test_debt.schedule_d.balance_at_close, 1000.00)

        self.assertEqual(q2_debt.schedule_d.incurred_prior, 1000.00)
        self.assertEqual(q2_debt.schedule_d.incurred_amount, 500.00)
        self.assertEqual(q2_debt.schedule_d.balance_at_close, 1500.00)

        self.assertEqual(q3_debt.schedule_d.incurred_prior, 1500.00)
        self.assertEqual(q3_debt.schedule_d.incurred_amount, 0.00)
        self.assertEqual(q3_debt.schedule_d.balance_at_close, 1500.00)

    def xtest_updating_debt(self):
        # create three reports
        test_q1_report_2026 = create_form3x(
            self.committee, "2026-01-01", "2026-03-31", {}
        )
        test_q2_report_2026 = create_form3x(
            self.committee, "2026-04-01", "2026-06-30", {}
        )
        test_q3_report_2026 = create_form3x(
            self.committee, "2026-07-01", "2026-08-31", {}
        )

        # create debt on first report
        self.assertEqual(Transaction.objects.all().count(), 3)
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=test_q1_report_2026,
        )
        self.assertEqual(Transaction.objects.all().count(), 4)

        # carry forward
        create_in_future_reports(test_debt)
        self.assertEqual(Transaction.objects.all().count(), 6)

        # get child debts
        q2_debt = Transaction.objects.filter(
            schedule_d__isnull=False,
            committee_account_id=test_debt.committee_account_id,
            reports__id=test_q2_report_2026.id,
        ).first()

        q3_debt = Transaction.objects.filter(
            schedule_d__isnull=False,
            committee_account_id=test_debt.committee_account_id,
            reports__id=test_q3_report_2026.id,
        ).first()

        self.assertIsNotNone(q2_debt)
        self.assertIsNotNone(q3_debt)

        # Set debt 2's incurred amount
        q2_debt.schedule_d.incurred_amount = 500.00
        q2_debt.schedule_d.save()

        process_aggregation_for_debts(test_debt)

        update_payload = {
            "children": [],
            "committee_account": self.committee.id,
            "id": test_debt.id,
            "transaction_type_identifier": test_debt.transaction_type_identifier,
            "aggregation_group": test_debt.aggregation_group,
            "transaction_id": test_debt.transaction_id,
            "entity_type": test_debt.entity_type,
            "memo_code": test_debt.memo_code,
            "contact_1_id": test_debt.contact_1.id,
            "form_type": test_debt.form_type,
            "name": test_debt.contact_1.name,
            "date": test_debt.get_date(),
            "loan_balance": test_debt.schedule_d.balance_at_close,
            "creditor_organization_name": test_debt.contact_1.name,
            "creditor_street_1": test_debt.contact_1.street_1,
            "creditor_city": test_debt.contact_1.city,
            "creditor_state": test_debt.contact_1.state,
            "creditor_zip": test_debt.contact_1.zip,
            "purpose_of_debt_or_obligation": "TESTING TESTING",
            "incurred_amount": test_debt.schedule_d.incurred_amount,
            "incurred_prior": test_debt.schedule_d.incurred_prior,
            "payment_prior": test_debt.schedule_d.payment_prior,
            "balance_at_close": test_debt.schedule_d.balance_at_close,
            "report_coverage_from_date": test_debt.reports.first().coverage_from_date,
            "report_ids": [str(test_debt.reports.first().id)],
            "can_delete": True,
            "schema_name": "DEBTS",
            "schedule_id": "D",
            "fields_to_validate": ["incurred_amount"],
        }
        self.send_viewset_put_request(
            f"api/v1/transactions/{test_debt.id}/",
            update_payload,
            TransactionViewSet,
            "update",
            pk=test_debt.id,
            committee=self.committee,
        )

        # Test assertions
        test_debt.refresh_from_db()
        q2_debt.refresh_from_db()
        q3_debt.refresh_from_db()

        # Check to make sure that schedule d id's are still unique
        self.assertEqual(test_debt.schedule_d.incurred_prior, 0.00)
        self.assertEqual(test_debt.schedule_d.incurred_amount, 1000.00)
        self.assertEqual(test_debt.schedule_d.balance_at_close, 1000.00)

        self.assertEqual(q2_debt.schedule_d.incurred_prior, 1000.00)
        self.assertEqual(q2_debt.schedule_d.incurred_amount, 500.00)
        self.assertEqual(q2_debt.schedule_d.balance_at_close, 1500.00)

        self.assertEqual(q3_debt.schedule_d.incurred_prior, 1500.00)
        self.assertEqual(q3_debt.schedule_d.incurred_amount, 0.00)
        self.assertEqual(q3_debt.schedule_d.balance_at_close, 1500.00)

    def xtest_create_schedule_f_debt_repayment(self):
        """Making a schedule f debt repayment should reduce the balance accordingly"""
        # create q1 and associated debt
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=test_q1_report_2025,
        )
        process_aggregation_for_debts(test_debt)

        # pay off debt on q2 and confirm q3 carry foward debt deleted
        test_schedule_f_debt_repayment = self.create_schedule_f_debt_repayment_payload(
            test_debt,
            test_q1_report_2025,
            "2025-04-03",
            150.00,
        )

        response = self.view.create(self.post_request(test_schedule_f_debt_repayment))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Transaction.objects.get(pk=test_debt.id).balance_at_close,
            850.00,
        )

    def xtest_delete_schedule_f_debt_repayment(self):
        """Making a schedule f debt repayment should reduce the balance accordingly"""
        # create q1 and associated debt
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )
        test_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=test_q1_report_2025,
        )
        process_aggregation_for_debts(test_debt)

        test_schedule_f_debt_repayment = self.create_schedule_f_debt_repayment_payload(
            test_debt,
            test_q1_report_2025,
            "2025-04-03",
            350.00,
        )

        response = self.view.create(self.post_request(test_schedule_f_debt_repayment))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Transaction.objects.get(pk=test_debt.id).balance_at_close,
            650.00,
        )
        repayment = Transaction.objects.filter(debt_id=test_debt.id).first()

        self.send_viewset_delete_request(
            f"api/v1/transactions/{self.transaction.id}/",
            TransactionViewSet,
            "destroy",
            pk=repayment.id,
        )
        test_debt.refresh_from_db()
        self.assertEqual(test_debt.schedule_d.balance_at_close, 1000.00)

    def create_loan_repayment_payload(
        self,
        loan: Transaction,
        report: Report,
        repayment_date: str,
        repayment_amount: int,
    ):
        loan_representation = self.transaction_serializer.to_representation(loan)
        loan_repayment_payload = deepcopy(self.payloads["LOAN_REPAYMENT"])
        loan_repayment_payload["contact_1"] = loan_representation["contact_1"]
        loan_repayment_payload["contact_1_id"] = loan_representation["contact_1_id"]
        loan_repayment_payload["loan"] = loan_representation
        loan_repayment_payload["loan_id"] = loan_representation["id"]
        loan_repayment_payload["report_ids"] = [str(report.id)]
        loan_repayment_payload["expenditure_date"] = repayment_date
        loan_repayment_payload["expenditure_amount"] = repayment_amount
        return loan_repayment_payload

    def create_loan_repayment_received_payload(
        self,
        loan: Transaction,
        report: Report,
        repayment_date: str,
        repayment_amount: int,
    ):
        loan_representation = self.transaction_serializer.to_representation(loan)
        loan_repayment_payload = deepcopy(self.payloads["LOAN_REPAYMENT_RECEIVED"])
        loan_repayment_payload["contact_1"] = loan_representation["contact_1"]
        loan_repayment_payload["contact_1_id"] = loan_representation["contact_1_id"]
        loan_repayment_payload["loan"] = loan_representation
        loan_repayment_payload["loan_id"] = loan_representation["id"]
        loan_repayment_payload["report_ids"] = [str(report.id)]
        loan_repayment_payload["contribution_date"] = repayment_date
        loan_repayment_payload["contribution_amount"] = repayment_amount
        return loan_repayment_payload

    def create_debt_repayment_payload(
        self,
        debt: Transaction,
        report: Report,
        repayment_date: str,
        repayment_amount: int,
    ):
        debt_representation = self.transaction_serializer.to_representation(debt)
        debt_repayment_payload = deepcopy(self.payloads["DEBT_REPAYMENT"])
        debt_repayment_payload["contact_1"] = debt_representation["contact_1"]
        debt_repayment_payload["contact_1_id"] = debt_representation["contact_1_id"]
        debt_repayment_payload["debt"] = debt_representation
        debt_repayment_payload["debt_id"] = debt_representation["id"]
        debt_repayment_payload["report_ids"] = [str(report.id)]
        debt_repayment_payload["expenditure_date"] = repayment_date
        debt_repayment_payload["expenditure_amount"] = repayment_amount
        return debt_repayment_payload

    def create_schedule_f_debt_repayment_payload(
        self,
        debt: Transaction,
        report: Report,
        repayment_date: str,
        repayment_amount: int,
    ):
        debt_representation = self.transaction_serializer.to_representation(debt)
        schedule_f_debt_repayment_payload = deepcopy(
            self.payloads["COORDINATED_PARTY_EXPENDITURE"]
        )
        schedule_f_debt_repayment_payload["contact_1"] = debt_representation["contact_1"]
        schedule_f_debt_repayment_payload["contact_1_id"] = debt_representation[
            "contact_1_id"
        ]
        schedule_f_debt_repayment_payload["debt"] = debt_representation
        schedule_f_debt_repayment_payload["debt_id"] = debt_representation["id"]
        schedule_f_debt_repayment_payload["report_ids"] = [str(report.id)]
        schedule_f_debt_repayment_payload["expenditure_date"] = repayment_date
        schedule_f_debt_repayment_payload["expenditure_amount"] = repayment_amount
        return schedule_f_debt_repayment_payload

    def xtest_schedule_f_aggregation(self):
        report = create_form3x(
            self.committee, "2023-01-01", "2023-03-31", {}, report_code="Q1"
        )
        contact_org = create_test_organization_contact(
            "Testerson Inc.",
            self.committee.id,
            {
                "city": "Testville",
                "country": "USA",
                "state": "AK",
                "street_1": "1234 Test Ln",
                "street_2": None,
                "telephone": None,
                "zip": "12345",
            },
        )
        contact_can = create_test_candidate_contact(
            "Testerson",
            "Philip",
            self.committee.id,
            "S6MT00162",
            "S",
            "MT",
            None,
            {
                "city": "HELENA",
                "country": "USA",
                "employer": None,
                "middle_name": None,
                "occupation": None,
                "prefix": None,
                "state": "MT",
                "street_1": "PO BOX 1135",
                "street_2": None,
                "suffix": None,
                "telephone": None,
                "zip": "59624",
            },
        )
        contact_can_2 = create_test_candidate_contact(
            "Testerson",
            "George",
            self.committee.id,
            "S6MT00163",
            "S",
            "MT",
            None,
            {
                "city": "HELENA",
                "country": "USA",
                "employer": None,
                "middle_name": None,
                "occupation": None,
                "prefix": None,
                "state": "MT",
                "street_1": "PO BOX 1135",
                "street_2": None,
                "suffix": None,
                "telephone": None,
                "zip": "59624",
            },
        )
        contact_com = create_test_committee_contact(
            "Testersons United",
            "C12344321",
            self.committee.id,
            {
                "city": "BILLINGS",
                "country": "USA",
                "state": "MT",
                "street_1": "PO BOX 558",
                "telephone": "+1 3144010501",
                "zip": "59103",
            },
        )
        self.view.request.query_params["report_id"] = report.id

        a = create_schedule_f(
            type="COORDINATED_PARTY_EXPENDITURE",
            committee=self.committee,
            contact_1=contact_org,
            contact_2=contact_can,
            contact_3=contact_com,
            report=report,
            schedule_data={
                "expenditure_amount": 125.00,
                "expenditure_date": "2023-02-11",
                "general_election_year": "2024",
            },
        )
        b = create_schedule_f(
            type="COORDINATED_PARTY_EXPENDITURE",
            committee=self.committee,
            contact_1=contact_org,
            contact_2=contact_can,
            contact_3=contact_com,
            report=report,
            schedule_data={
                "expenditure_amount": 75.00,
                "expenditure_date": "2023-02-15",
                "general_election_year": "2024",
            },
        )
        c = create_schedule_f(
            type="COORDINATED_PARTY_EXPENDITURE",
            committee=self.committee,
            contact_1=contact_org,
            contact_2=contact_can_2,
            contact_3=contact_com,
            report=report,
            schedule_data={
                "expenditure_amount": 100.00,
                "expenditure_date": "2023-02-20",
                "general_election_year": "2024",
            },
        )
        d = create_schedule_f(
            type="COORDINATED_PARTY_EXPENDITURE",
            committee=self.committee,
            contact_1=contact_org,
            contact_2=contact_can,
            contact_3=contact_com,
            report=report,
            schedule_data={
                "expenditure_amount": 50.00,
                "expenditure_date": "2023-02-25",
                "general_election_year": "2024",
            },
        )

        trans_a = Transaction.objects.get(id=a.id)
        trans_b = Transaction.objects.get(id=b.id)
        trans_c = Transaction.objects.get(id=c.id)
        trans_d = Transaction.objects.get(id=d.id)

        self.assertEqual(trans_a.schedule_f.general_election_year, "2024")
        self.assertEqual(trans_a.schedule_f.expenditure_amount, 125.00)

        process_aggregation_by_payee_candidate(trans_c)
        process_aggregation_by_payee_candidate(trans_a)

        trans_b.refresh_from_db()
        self.assertEqual(trans_b.schedule_f.aggregate_general_elec_expended, 200.00)

        trans_c.refresh_from_db()
        self.assertEqual(trans_c.schedule_f.aggregate_general_elec_expended, 100.00)

        trans_d.refresh_from_db()
        self.assertEqual(trans_d.schedule_f.aggregate_general_elec_expended, 250.00)

    def xtest_schedule_f_aggregation_edge_cases(self):
        report = create_form3x(
            self.committee, "2023-01-01", "2023-03-31", {}, report_code="Q1"
        )
        contact_org = create_test_organization_contact(
            "Testerson Inc.",
            self.committee.id,
            {
                "city": "Testville",
                "country": "USA",
                "state": "AK",
                "street_1": "1234 Test Ln",
                "street_2": None,
                "telephone": None,
                "zip": "12345",
            },
        )
        contact_can = create_test_candidate_contact(
            "Testerson",
            "Philip",
            self.committee.id,
            "S6MT00162",
            "S",
            "MT",
            None,
            {
                "city": "HELENA",
                "country": "USA",
                "employer": None,
                "middle_name": None,
                "occupation": None,
                "prefix": None,
                "state": "MT",
                "street_1": "PO BOX 1135",
                "street_2": None,
                "suffix": None,
                "telephone": None,
                "zip": "59624",
            },
        )
        contact_com = create_test_committee_contact(
            "Testersons United",
            "C12344321",
            self.committee.id,
            {
                "city": "BILLINGS",
                "country": "USA",
                "state": "MT",
                "street_1": "PO BOX 558",
                "telephone": "+1 3144010501",
                "zip": "59103",
            },
        )

        transaction_1_data = gen_schedule_f_request_data(
            str(report.id),
            "153.00",
            "2024-01-12",
            "2022",
            contact_org,
            contact_can,
            contact_com,
        )
        transaction_2_data = gen_schedule_f_request_data(
            str(report.id),
            "47.00",
            "2024-01-13",
            "2022",
            contact_org,
            contact_can,
            contact_com,
        )

        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request(transaction_1_data)

        # Test standard aggregation
        transaction_1 = view_set.save_transaction(transaction_1_data, view_set.request)
        transaction_2 = view_set.save_transaction(transaction_2_data, view_set.request)

        self.assertEqual(transaction_1.schedule_f.aggregate_general_elec_expended, 153.00)
        self.assertEqual(transaction_2.schedule_f.aggregate_general_elec_expended, 200.00)

        # Test leapfrogging forward
        move_transaction_1_data = {
            **transaction_1_data,
            "expenditure_date": "2024-01-15",
            "id": transaction_1.id,
            "report_ids": [str(report.id)],
        }

        transaction_1 = view_set.save_transaction(
            move_transaction_1_data, view_set.request
        )
        transaction_2.refresh_from_db()

        self.assertEqual(transaction_1.schedule_f.aggregate_general_elec_expended, 200.00)
        self.assertEqual(transaction_2.schedule_f.aggregate_general_elec_expended, 47.00)

        # Test leapfrogging backward
        move_transaction_1_again_data = {
            **move_transaction_1_data,
            "expenditure_date": "2024-01-10",
            "report_ids": [str(report.id)],
        }

        transaction_1 = view_set.save_transaction(
            move_transaction_1_again_data, view_set.request
        )
        transaction_2.refresh_from_db()

        self.assertEqual(transaction_1.schedule_f.aggregate_general_elec_expended, 153.00)
        self.assertEqual(transaction_2.schedule_f.aggregate_general_elec_expended, 200.00)

        # Test change GE year
        change_ge_transaction_1_data = {
            **move_transaction_1_again_data,
            "general_election_year": "1999",
            "report_ids": [str(report.id)],
        }

        transaction_1 = view_set.save_transaction(
            change_ge_transaction_1_data, view_set.request
        )
        transaction_2.refresh_from_db()

        self.assertEqual(transaction_1.schedule_f.aggregate_general_elec_expended, 153.00)
        self.assertEqual(transaction_2.schedule_f.aggregate_general_elec_expended, 47.00)

        # Test change GE year back
        change_ge_transaction_1_back_data = {
            **move_transaction_1_again_data,
            "general_election_year": "2022",
            "report_ids": [str(report.id)],
        }

        transaction_1 = view_set.save_transaction(
            change_ge_transaction_1_back_data, view_set.request
        )
        transaction_2.refresh_from_db()

        self.assertEqual(transaction_1.schedule_f.aggregate_general_elec_expended, 153.00)
        self.assertEqual(transaction_2.schedule_f.aggregate_general_elec_expended, 200.00)

    def xtest_previous_transaction_by_payee_candidate(self):
        report = create_form3x(
            self.committee, "2023-01-01", "2023-03-31", {}, report_code="Q1"
        )
        contact_org = create_test_organization_contact(
            "Testerson Inc.",
            self.committee.id,
            {
                "city": "Testville",
                "country": "USA",
                "state": "AK",
                "street_1": "1234 Test Ln",
                "street_2": None,
                "telephone": None,
                "zip": "12345",
            },
        )
        contact_can = create_test_candidate_contact(
            "Testerson",
            "Philip",
            self.committee.id,
            "S6MT00162",
            "S",
            "MT",
            None,
            {
                "city": "HELENA",
                "country": "USA",
                "employer": None,
                "middle_name": None,
                "occupation": None,
                "prefix": None,
                "state": "MT",
                "street_1": "PO BOX 1135",
                "street_2": None,
                "suffix": None,
                "telephone": None,
                "zip": "59624",
            },
        )
        contact_com = create_test_committee_contact(
            "Testersons United",
            "C12344321",
            self.committee.id,
            {
                "city": "BILLINGS",
                "country": "USA",
                "state": "MT",
                "street_1": "PO BOX 558",
                "telephone": "+1 3144010501",
                "zip": "59103",
            },
        )

        transaction_1_data = gen_schedule_f_request_data(
            str(report.id),
            "153.00",
            "2024-01-12",
            "2022",
            contact_org,
            contact_can,
            contact_com,
        )
        transaction_2_data = gen_schedule_f_request_data(
            str(report.id),
            "47.00",
            "2024-01-13",
            "2022",
            contact_org,
            contact_can,
            contact_com,
        )
        transaction_3_data = gen_schedule_f_request_data(
            str(report.id),
            "25.00",
            "2024-01-10",
            "2021",
            contact_org,
            contact_can,
            contact_com,
        )

        view_set = TransactionViewSet()
        view_set.format_kwarg = {}
        view_set.request = self.post_request(transaction_1_data)
        view_set.action = "previous_transaction_by_payee_candidate"

        # Test standard aggregation
        transaction_1 = view_set.save_transaction(transaction_1_data, view_set.request)
        transaction_2 = view_set.save_transaction(transaction_2_data, view_set.request)
        transaction_3 = view_set.save_transaction(transaction_3_data, view_set.request)

        params = {
            "contact_2_id": str(contact_can.id),
            "date": "2024-01-10",
            "aggregation_group": "COORDINATED_PARTY_EXPENDITURES",
            "general_election_year": "2022",
        }
        self._run_payee_candidate_test(view_set, params, 200)

        # No date should return 400
        params["date"] = ""
        self._run_payee_candidate_test(view_set, params, 400)

        # No Contact ID should return 400
        params["date"] = "2024-01-12"
        params["contact_2_id"] = ""
        self._run_payee_candidate_test(view_set, params, 400)

        # No aggregation_group should return 400
        params["contact_2_id"] = str(contact_can.id)
        params["aggregation_group"] = ""
        self._run_payee_candidate_test(view_set, params, 400)

        # No general_election_year should return 400
        params["aggregation_group"] = "COORDINATED_PARTY_EXPENDITURES"
        params["general_election_year"] = ""
        self._run_payee_candidate_test(view_set, params, 400)

        params["general_election_year"] = "2022"
        response = view_set.previous_transaction_by_payee_candidate(
            self.post_request({}, params)
        )
        self.assertEqual(
            response.data["aggregate_general_elec_expended"],
            Decimal(transaction_1.schedule_f.aggregate_general_elec_expended),
        )

        params["date"] = "2024-01-13"
        response = view_set.previous_transaction_by_payee_candidate(
            self.post_request({}, params)
        )
        self.assertEqual(
            response.data["aggregate_general_elec_expended"],
            Decimal(transaction_2.schedule_f.aggregate_general_elec_expended),
        )

        params["date"] = "2024-01-15"
        params["contact_2_id"] = str(contact_com.id)
        self._run_payee_candidate_test(view_set, params, 200)

        params["general_election_year"] = "2020"
        params["contact_2_id"] = str(contact_can.id)
        self._run_payee_candidate_test(view_set, params, 200)

        params["aggregation_group"] = "THIS_DOESNT_MATCH_ANYTHING"
        params["general_election_year"] = "2022"
        self._run_payee_candidate_test(view_set, params, 200)

        params["transaction_id"] = str(transaction_3.id)
        params["aggregation_group"] = "COORDINATED_PARTY_EXPENDITURES"
        response = view_set.previous_transaction_by_payee_candidate(
            self.post_request({}, params)
        )
        self.assertEqual(
            response.data["aggregate_general_elec_expended"],
            transaction_2.schedule_f.aggregate_general_elec_expended,
        )

    def xtest_adjust_running_totals_schedule_f_year_behavior(self):
        view_set = TransactionViewSet()
        cases = [
            ("2024", Decimal("25.00")),
            ("2022", Decimal("50.00")),
        ]

        for source_election_year, expected_schedule_f_aggregate in cases:
            with self.subTest(source_election_year=source_election_year):
                target_transaction = create_schedule_f(
                    type="COORDINATED_PARTY_EXPENDITURE",
                    committee=self.committee,
                    contact_1=self.test_org_contact,
                    contact_2=self.contact_2,
                    contact_3=self.test_com_contact,
                    schedule_data={
                        "expenditure_amount": "10.00",
                        "expenditure_date": "2024-01-10",
                        "general_election_year": "2024",
                    },
                )

                source_transaction = create_schedule_f(
                    type="COORDINATED_PARTY_EXPENDITURE",
                    committee=self.committee,
                    contact_1=self.test_org_contact,
                    contact_2=self.contact_2,
                    contact_3=self.test_com_contact,
                    schedule_data={
                        "expenditure_amount": "25.00",
                        "expenditure_date": "2024-01-11",
                        "general_election_year": source_election_year,
                    },
                )

                target = (
                    Transaction.objects.get_previous_queryset()
                    .select_related("schedule_f")
                    .get(id=target_transaction.id)
                )
                source = (
                    Transaction.objects.get_previous_queryset()
                    .select_related("schedule_f")
                    .get(id=source_transaction.id)
                )

                target.aggregate = Decimal("200.00")
                target.calendar_ytd_per_election_office = Decimal("300.00")
                target.schedule_f.aggregate_general_elec_expended = Decimal("50.00")

                view_set.adjust_running_totals(target, source)

                self.assertEqual(target.aggregate, Decimal("175.00"))
                self.assertEqual(
                    target.calendar_ytd_per_election_office,
                    Decimal("275.00"),
                )
                self.assertEqual(
                    target.schedule_f.aggregate_general_elec_expended,
                    expected_schedule_f_aggregate,
                )

    def xtest_committee_locked_parent_transaction(self):
        other_committee = CommitteeAccount(committee_id="C12344321")

        other_committee.save()

        receipt_data = {
            "date": "2023-01-01",
            "amount": "200.00",
            "group": "GENERAL",
            "memo": True,
        }

        good_contact = create_test_individual_contact("Good", "Guy", other_committee.id)
        evil_contact = create_test_individual_contact("Evil", "Guy", self.committee.id)

        original_transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            other_committee,
            good_contact,
            receipt_data["date"],
            receipt_data["amount"],
            group=receipt_data["group"],
            report=None,
            memo_code=receipt_data["memo"],
        )

        payload = self.payloads["INDIVIDUAL_RECEIPT"]
        payload["contact_1_id"] = evil_contact.id
        payload["parent_transaction_id"] = original_transaction.id
        payload.pop("contact_1")

    def xtest_create_with_contact_of_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000001")
        other_contact_1 = create_test_individual_contact(
            "last name",
            "First name",
            other_committee.id,
            {
                "street_1": "123 test street",
                "city": "testville",
                "state": "AK",
                "zip": "12345",
            },
        )
        payload = deepcopy(self.payloads["IN_KIND"])
        payload["contact_1"] = {}
        payload["contact_1_id"] = other_contact_1.id
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )

        self.assertEqual(response.status_code, 400)

    def _run_payee_candidate_test(self, view_set, params, expected):
        response = view_set.previous_transaction_by_payee_candidate(
            self.post_request({}, params)
        )

        self.assertEqual(response.status_code, expected)

    def xtest_create_transaction_with_debt_from_other_committee_fails(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000003")
        other_report = create_form3x(
            other_committee,
            "2025-01-01",
            "2025-03-31",
            {},
        )
        other_contact = create_test_organization_contact(
            "other-org-name",
            other_committee.id,
            {
                "street_1": "other test street",
                "city": "otherville",
                "state": "OH",
                "zip": "43215",
            },
        )

        foreign_debt = create_debt(
            other_committee,
            other_contact,
            "500.00",
            report=other_report,
        )

        committee_debt = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=self.q1_report,
        )

        payload = self.create_debt_repayment_payload(
            committee_debt,
            self.q1_report,
            "2025-04-03",
            350,
        )

        payload["debt_id"] = str(foreign_debt.id)

        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.committee,
        )

        self.assertEqual(response.status_code, 400)

    def xtest_update_transaction_with_debt_from_other_committee_fails(self):
        test_q1_report_2025 = create_form3x(
            self.committee, "2025-01-01", "2025-03-31", {}
        )

        debt_1 = create_debt(
            self.committee,
            self.test_org_contact,
            "1000.00",
            report=test_q1_report_2025,
        )

        committee_2 = CommitteeAccount.objects.create(committee_id="C00000001")

        test_q1_report_2025_committee_2 = create_form3x(
            committee_2, "2025-01-01", "2025-03-31", {}
        )

        test_org_contact_committee_2 = create_test_organization_contact(
            "test-org-name2",
            committee_2.id,
            {
                "street_1": "test_sa2",
                "street_2": "test_sa2",
                "city": "test_c2",
                "state": "AL",
                "zip": "12345",
                "telephone": "555-555-5556",
                "country": "USA",
            },
        )

        debt_2 = create_debt(
            committee_2,
            test_org_contact_committee_2,
            "500.00",
            report=test_q1_report_2025_committee_2,
        )

        process_aggregation_for_debts(debt_1)
        process_aggregation_for_debts(debt_2)

        repayment_payload = self.create_debt_repayment_payload(
            debt_1,
            test_q1_report_2025,
            "2025-04-03",
            350,
        )

        create_response = self.send_viewset_post_request(
            "api/v1/transactions/",
            repayment_payload,
            TransactionViewSet,
            "create",
        )
        self.assertEqual(create_response.status_code, 200)

        repayment_id = create_response.data
        repayment = Transaction.objects.get(pk=repayment_id)

        self.assertEqual(repayment.debt_id, debt_1.id)

        repayment_payload["debt_id"] = str(debt_2.id)

        response = self.send_viewset_put_request(
            f"api/v1/transactions/{repayment.id}/",
            repayment_payload,
            TransactionViewSet,
            "update",
            pk=repayment.id,
        )

        self.assertEqual(response.status_code, 400)

    def xtest_update_itemization_aggregation_unaggregate_individual_receipt(self):
        test_q1_report = create_form3x(self.committee, "2026-01-01", "2026-02-01", {})
        test_ind_receipt_1 = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            "2026-01-01",
            100,
            "GENERAL",
            report=test_q1_report,
        )
        test_ind_receipt_2 = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            "2026-01-02",
            50,
            "GENERAL",
            report=test_q1_report,
        )
        test_ind_receipt_3 = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            "2026-01-03",
            10,
            "GENERAL",
            report=test_q1_report,
        )

        # FORCE UNAGGREGATE
        test_unaggregate_payload = {
            "force_unaggregated": True,
            "schedule_id": "A",
            "schema_name": "INDIVIDUAL_RECEIPT",
        }

        id = test_ind_receipt_2.id
        self.send_viewset_put_request(
            f"api/v1/transactions/{id}/update-itemization-aggregation/",
            test_unaggregate_payload,
            TransactionViewSet,
            "update_itemization_aggregation",
            pk=id,
        )
        test_ind_receipt_1.refresh_from_db()
        test_ind_receipt_2.refresh_from_db()
        test_ind_receipt_3.refresh_from_db()

        # receipt 1
        self.assertEqual(
            test_ind_receipt_1.schedule_a.contribution_amount,
            100,
        )
        self.assertEqual(
            test_ind_receipt_1.aggregate,
            100,
        )

        # receipt 2
        self.assertEqual(
            test_ind_receipt_2.schedule_a.contribution_amount,
            50,
        )
        self.assertEqual(
            test_ind_receipt_2.aggregate,
            100,
        )

        # receipt 3
        self.assertEqual(
            test_ind_receipt_3.schedule_a.contribution_amount,
            10,
        )
        self.assertEqual(
            test_ind_receipt_3.aggregate,
            110,
        )

        # FORCE AGGREGATE
        test_aggregate_payload = {
            "force_unaggregated": False,
            "schedule_id": "A",
            "schema_name": "INDIVIDUAL_RECEIPT",
        }

        id = test_ind_receipt_2.id
        self.send_viewset_put_request(
            f"api/v1/transactions/{id}/update-itemization-aggregation/",
            test_aggregate_payload,
            TransactionViewSet,
            "update_itemization_aggregation",
            pk=id,
        )
        test_ind_receipt_1.refresh_from_db()
        test_ind_receipt_2.refresh_from_db()
        test_ind_receipt_3.refresh_from_db()

        # receipt 1
        self.assertEqual(
            test_ind_receipt_1.schedule_a.contribution_amount,
            100,
        )
        self.assertEqual(
            test_ind_receipt_1.aggregate,
            100,
        )

        # receipt 2
        self.assertEqual(
            test_ind_receipt_2.schedule_a.contribution_amount,
            50,
        )
        self.assertEqual(
            test_ind_receipt_2.aggregate,
            150,
        )

        # receipt 3
        self.assertEqual(
            test_ind_receipt_3.schedule_a.contribution_amount,
            10,
        )
        self.assertEqual(
            test_ind_receipt_3.aggregate,
            160,
        )

    def xtest_update_itemization_aggregation_unaggregate_independent_expenditure(self):
        test_q1_report = create_form3x(self.committee, "2026-01-01", "2026-02-01", {})
        test_ie_1 = create_ie(
            self.committee,
            self.contact_1,
            "2026-01-01",
            None,
            "2026-01-01",
            "100.00",
            "P2026",
            self.contact_2,
            report=test_q1_report,
        )
        test_ie_2 = create_ie(
            self.committee,
            self.contact_1,
            "2026-01-02",
            None,
            "2026-01-02",
            "50.00",
            "P2026",
            self.contact_2,
            report=test_q1_report,
        )
        test_ie_3 = create_ie(
            self.committee,
            self.contact_1,
            "2026-01-03",
            None,
            "2026-01-03",
            "10.00",
            "P2026",
            self.contact_2,
            report=test_q1_report,
        )

        # FORCE UNAGGREGATE
        test_unaggregate_payload = {
            "force_unaggregated": True,
            "schedule_id": "E",
            "schema_name": "INDEPENDENT_EXPENDITURES",
        }

        id = test_ie_2.id
        response = self.send_viewset_put_request(
            f"api/v1/transactions/{id}/update-itemization-aggregation/",
            test_unaggregate_payload,
            TransactionViewSet,
            "update_itemization_aggregation",
            pk=id,
        )
        self.assertEqual(response.status_code, 200)
        test_ie_1.refresh_from_db()
        test_ie_2.refresh_from_db()
        test_ie_3.refresh_from_db()

        # ie 1
        self.assertEqual(
            test_ie_1.schedule_e.expenditure_amount,
            100,
        )
        self.assertEqual(
            test_ie_1._calendar_ytd_per_election_office,
            100,
        )

        # ie 2
        self.assertEqual(
            test_ie_2.schedule_e.expenditure_amount,
            50,
        )
        self.assertEqual(
            test_ie_2._calendar_ytd_per_election_office,
            100,
        )

        # ie 3
        self.assertEqual(
            test_ie_3.schedule_e.expenditure_amount,
            10,
        )
        self.assertEqual(
            test_ie_3._calendar_ytd_per_election_office,
            110,
        )

        # FORCE AGGREGATE
        test_aggregate_payload = {
            "force_unaggregated": False,
            "schedule_id": "E",
            "schema_name": "INDEPENDENT_EXPENDITURES",
        }

        id = test_ie_2.id
        self.send_viewset_put_request(
            f"api/v1/transactions/{id}/update-itemization-aggregation/",
            test_aggregate_payload,
            TransactionViewSet,
            "update_itemization_aggregation",
            pk=id,
        )
        test_ie_1.refresh_from_db()
        test_ie_2.refresh_from_db()
        test_ie_3.refresh_from_db()

        # ie 1
        self.assertEqual(
            test_ie_1.schedule_e.expenditure_amount,
            100,
        )
        self.assertEqual(
            test_ie_1._calendar_ytd_per_election_office,
            100,
        )

        # ie 2
        self.assertEqual(
            test_ie_2.schedule_e.expenditure_amount,
            50,
        )
        self.assertEqual(
            test_ie_2._calendar_ytd_per_election_office,
            150,
        )

        # ie 3
        self.assertEqual(
            test_ie_3.schedule_e.expenditure_amount,
            10,
        )
        self.assertEqual(
            test_ie_3._calendar_ytd_per_election_office,
            160,
        )

    def xtest_delete_marks_report_dirty(self):
        report = create_form3x(self.committee, "2026-01-01", "2026-02-01", {})
        report.calculation_status = CalculationState.CALCULATING.value
        report.save()
        transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            "2024-01-15",
            "100.00",
            report=report,
        )

        response = self.send_viewset_delete_request(
            f"api/v1/transactions/{transaction.id}/",
            TransactionViewSet,
            "destroy",
            pk=transaction.id,
        )

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

        report.refresh_from_db()
        self.assertEqual(report.calculation_status, None)

    def test_process_aggregation_for_entity_election_cycle(self):
        # Election cycle 1
        test_election_cycle_1_start_date = "2023-02-01"
        test_election_cycle_1_end_date = "2024-12-31"
        ElectionCycle.objects.create(
            committee_account=self.election_cycle_aggregate_test_committee_1,
            office=ElectionCycle.Office.SENATE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat(test_election_cycle_1_start_date),
            end_date=date.fromisoformat(test_election_cycle_1_end_date),
        )

        # Election cycle 2
        test_election_cycle_2_start_date = "2025-02-01"
        test_election_cycle_2_end_date = "2026-12-31"
        ElectionCycle.objects.create(
            committee_account=self.election_cycle_aggregate_test_committee_1,
            office=ElectionCycle.Office.SENATE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat(test_election_cycle_2_start_date),
            end_date=date.fromisoformat(test_election_cycle_2_end_date),
        )

        # Create transactions and verify election cycle aggregates

        # ======== CREATE TRANSACTION OUTSIDE ELECTION CYCLE ========

        # Transaction 0 (outside all election cycles)
        payload = deepcopy(self.election_cycle_aggregate_ind_receipt_payload)
        payload["contribution_date"] = "2023-01-01"
        payload["contribution_amount"] = "500.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_0 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_0.entity_election_cycle_to_date,
            None,
        )

        # ======== CREATE ELECTION CYCLE 1 TRANSACTIONS ========

        # Transaction 1 (inside election cycle 1)
        payload["contribution_date"] = "2023-02-01"
        payload["contribution_amount"] = "100.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_1 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )

        # Transaction 2 (inside election cycle 1)
        payload["contribution_date"] = "2023-02-05"
        payload["contribution_amount"] = "50.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_2 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("150.00"),
        )

        # Transaction 3 (inside election cycle 1)
        payload["contribution_date"] = "2023-02-10"
        payload["contribution_amount"] = "25.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_3 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("175.00"),
        )

        # ======== CREATE ELECTION CYCLE 2 TRANSACTIONS ========

        # Transaction 4 (inside election cycle 2)
        payload["contribution_date"] = "2025-02-01"
        payload["contribution_amount"] = "500.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_4 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )

        # Transaction 5 (inside election cycle 2)
        payload["contribution_date"] = "2025-02-05"
        payload["contribution_amount"] = "400.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_5 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("900.00"),
        )

        # Transaction 6 (inside election cycle 2)
        payload["contribution_date"] = "2025-02-10"
        payload["contribution_amount"] = "300.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_6 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1200.00"),
        )

        # ======== ADD ELECTION CYCLE 1 TRANSACTION ========
        self.assertEqual(
            test_transaction_0.entity_election_cycle_to_date,
            None,
        )
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("150.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("175.00"),
        )
        # Transaction 1a (inside election cycle 1)
        payload["contribution_date"] = "2023-02-02"
        payload["contribution_amount"] = "10.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_1a = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        test_transaction_1.refresh_from_db()
        test_transaction_1a.refresh_from_db()
        test_transaction_2.refresh_from_db()
        test_transaction_3.refresh_from_db()
        self.assertEqual(
            test_transaction_0.entity_election_cycle_to_date,
            None,
        )
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_1a.entity_election_cycle_to_date,
            Decimal("110.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("160.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("185.00"),
        )

        # ======== ADD ELECTION CYCLE 2 TRANSACTION ========
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("900.00"),
        )
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1200.00"),
        )
        # Transaction 4a (inside election cycle 2)
        payload["contribution_date"] = "2025-02-02"
        payload["contribution_amount"] = "75.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_4a = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        test_transaction_4.refresh_from_db()
        test_transaction_4a.refresh_from_db()
        test_transaction_5.refresh_from_db()
        test_transaction_6.refresh_from_db()
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_4a.entity_election_cycle_to_date,
            Decimal("575.00"),
        )
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("975.00"),
        )
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1275.00"),
        )

        # ======== UPDATE ELECTION CYCLE 1 TRANSACTION ========
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_1a.entity_election_cycle_to_date,
            Decimal("110.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("160.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("185.00"),
        )
        updated_payload = deepcopy(payload)
        updated_payload["id"] = test_transaction_1a.id
        updated_payload["contribution_date"] = (
            test_transaction_1a.schedule_a.contribution_date
        )
        updated_payload["contribution_amount"] = 15
        response = self.send_viewset_put_request(
            f"api/v1/transactions/{test_transaction_1a.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=test_transaction_1a.id,
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_1.refresh_from_db()
        test_transaction_1a.refresh_from_db()
        test_transaction_2.refresh_from_db()
        test_transaction_3.refresh_from_db()
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_1a.entity_election_cycle_to_date,
            Decimal("115.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("165.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("190.00"),
        )

        # ======== DELETE ELECTION CYCLE 1 TRANSACTION ========
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_1a.entity_election_cycle_to_date,
            Decimal("115.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("165.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("190.00"),
        )
        response = self.send_viewset_delete_request(
            f"api/v1/transactions/{test_transaction_1a.id}/",
            TransactionViewSet,
            "destroy",
            pk=test_transaction_1a.id,
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        self.assertEqual(response.status_code, 204)
        test_transaction_1.refresh_from_db()
        test_transaction_2.refresh_from_db()
        test_transaction_3.refresh_from_db()
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("150.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("175.00"),
        )

        # ======== MOVE ELECTION CYCLE 1 TRANSACTION TO ELECTION CYCLE 2 ========
        # election cycle 1 transactions
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("150.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("175.00"),
        )
        # election cycle 2 transactions
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_4a.entity_election_cycle_to_date,
            Decimal("575.00"),
        )
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("975.00"),
        )
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1275.00"),
        )
        updated_payload = deepcopy(payload)
        updated_payload["id"] = test_transaction_2.id
        updated_payload["contribution_date"] = "2025-02-03"
        updated_payload["contribution_amount"] = "50.00"
        response = self.send_viewset_put_request(
            f"api/v1/transactions/{test_transaction_2.id}/",
            updated_payload,
            TransactionViewSet,
            "update",
            pk=test_transaction_2.id,
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_1.refresh_from_db()
        test_transaction_1a.refresh_from_db()
        test_transaction_2.refresh_from_db()
        test_transaction_3.refresh_from_db()
        test_transaction_4.refresh_from_db()
        test_transaction_4a.refresh_from_db()
        test_transaction_5.refresh_from_db()
        test_transaction_6.refresh_from_db()
        # election cycle 1 transactions
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("125.00"),
        )
        # election cycle 2 transactions
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_4a.entity_election_cycle_to_date,
            Decimal("575.00"),
        )
        # test_transaction_2 has moved to election cycle 2
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("625.00"),
        )
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("1025.00"),
        )
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1325.00"),
        )

        # ======== CREATE TRANSACTION OUTSIDE ELECTION CYCLE ========

        # Transaction 7 (outside all election cycles)
        payload["contribution_date"] = "2023-01-02"
        payload["contribution_amount"] = "1000.00"
        response = self.send_viewset_post_request(
            "/api/v1/transactions/",
            payload,
            TransactionViewSet,
            "create",
            committee=self.election_cycle_aggregate_test_committee_1,
        )
        test_transaction_7 = Transaction.objects.get(pk=response.data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            test_transaction_7.entity_election_cycle_to_date,
            None,
        )

        # ======== VERIFY ENTITY/ELECTION_CYCLE AGGREGATES ========

        # test_transaction_0
        test_transaction_0.refresh_from_db()
        self.assertEqual(
            test_transaction_0.aggregate,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_0.entity_election_cycle_to_date,
            None,
        )

        # test_transaction_1
        test_transaction_1.refresh_from_db()
        self.assertEqual(
            test_transaction_1.aggregate,
            Decimal("1600.00"),
        )
        self.assertEqual(
            test_transaction_1.entity_election_cycle_to_date,
            Decimal("100.00"),
        )

        # test_transaction_2 (NOW IN ELECTION CYCLE 2)
        test_transaction_2.refresh_from_db()
        self.assertEqual(
            test_transaction_2.aggregate,
            Decimal("625.00"),
        )
        self.assertEqual(
            test_transaction_2.entity_election_cycle_to_date,
            Decimal("625.00"),
        )

        # test_transaction_3
        test_transaction_3.refresh_from_db()
        self.assertEqual(
            test_transaction_3.aggregate,
            Decimal("1625.00"),
        )
        self.assertEqual(
            test_transaction_3.entity_election_cycle_to_date,
            Decimal("125.00"),
        )

        # test_transaction_4
        test_transaction_4.refresh_from_db()
        self.assertEqual(
            test_transaction_4.aggregate,
            Decimal("500.00"),
        )
        self.assertEqual(
            test_transaction_4.entity_election_cycle_to_date,
            Decimal("500.00"),
        )

        # test_transaction_5
        test_transaction_5.refresh_from_db()
        self.assertEqual(
            test_transaction_5.aggregate,
            Decimal("1025.00"),
        )
        self.assertEqual(
            test_transaction_5.entity_election_cycle_to_date,
            Decimal("1025.00"),
        )

        # test_transaction_6
        test_transaction_6.refresh_from_db()
        self.assertEqual(
            test_transaction_6.aggregate,
            Decimal("1325.00"),
        )
        self.assertEqual(
            test_transaction_6.entity_election_cycle_to_date,
            Decimal("1325.00"),
        )

        # test_transaction_7
        test_transaction_7.refresh_from_db()
        self.assertEqual(
            test_transaction_7.aggregate,
            Decimal("1500.00"),
        )
        self.assertEqual(
            test_transaction_7.entity_election_cycle_to_date,
            None,
        )
