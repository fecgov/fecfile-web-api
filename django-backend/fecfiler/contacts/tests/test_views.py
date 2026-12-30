import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch, Mock
import uuid

from django.test import tag
from ..models import Contact
from ..shared_models import ContactType
from fecfiler.committee_accounts.models import CommitteeAccount
from ..views import ContactListPagination, ContactViewSet, DeletedContactsViewSet
from .utils import create_test_individual_contact
from fecfiler.shared.viewset_test import FecfilerViewSetTest

CANDIDATE_RESULTS = [
    {"name": "LNAME, FNAME I", "candidate_id": "P60012143", "office_sought": "P"},
    {
        "name": "LNAME, FNAME",
        "candidate_id": "P60012465",
        "office_sought": "P",
    },
]
COMMITTEE_RESULTS = [
    {"name": "GUY FOR PRESIDENT", "id": "C00703975", "is_active": "true"},
    {"name": "GUY VICTORY FUND", "id": "C00744946", "is_active": "true"},
]
MOCK_CANDIDATE_RESULTS = {"results": CANDIDATE_RESULTS}
MOCK_COMMITTEE_RESULTS = {"results": COMMITTEE_RESULTS}


class MockResponse:
    def __init__(self, json_data, status_code):
        self.json_data = deepcopy(json_data)
        self.status_code = status_code

    def json(self):
        return self.json_data

    def raise_for_status(self):
        return


def mocked_requests_get_candidates(*args, **kwargs):
    return MockResponse(MOCK_CANDIDATE_RESULTS, 200)


def mocked_requests_get_committees(*args, **kwargs):
    return MockResponse(MOCK_COMMITTEE_RESULTS, 200)


class ContactViewSetTest(FecfilerViewSetTest):
    fixtures = ["test_contacts", "C01234567_user_and_committee"]

    def setUp(self):
        super().setUp()

    def _create_active_and_deleted_contacts(
        self,
        committee_uuid,
        active_first="Contact",
        active_last="Active",
        deleted_first="Contact",
        deleted_last="Deleted",
    ):
        active_contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name=active_last,
            first_name=active_first,
            committee_account_id=committee_uuid,
        )
        deleted_contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name=deleted_last,
            first_name=deleted_first,
            committee_account_id=committee_uuid,
        )
        deleted_contact.delete()
        return active_contact, deleted_contact

    def _get_committee_contact_count(self, committee_uuid):
        return Contact.all_objects.filter(committee_account_id=committee_uuid).count()

    def _post_e2e_delete_all_contacts(self, committee=None):
        return self.send_viewset_post_request(
            "/api/v1/contacts/e2e-delete-all-contacts",
            {},
            ContactViewSet,
            "e2e_delete_all_contacts",
            committee=committee,
        )

    def _assert_committee_contacts_purged(
        self, committee_uuid, active_contact_id, deleted_contact_id
    ):
        self.assertFalse(Contact.all_objects.filter(id=active_contact_id).exists())
        self.assertFalse(Contact.all_objects.filter(id=deleted_contact_id).exists())
        self.assertEqual(self._get_committee_contact_count(committee_uuid), 0)
        self.assertEqual(
            Contact.objects.filter(committee_account_id=committee_uuid).count(), 0
        )

    @patch("requests.get", side_effect=mocked_requests_get_candidates)
    def test_candidate_no_candidate_id(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/candidate",
            ContactViewSet,
            "candidate",
        )

        self.assertEqual(response.status_code, 400)

    @patch("requests.get", side_effect=mocked_requests_get_candidates)
    def test_candidate(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/candidate?candidate_id=P60012143",
            ContactViewSet,
            "candidate",
        )
        expected_json = CANDIDATE_RESULTS[0]
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(str(response.content, encoding="utf8"), expected_json)

    def test_candidate_lookup_no_auth(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/candidate_lookup?q=test",
            ContactViewSet,
            "candidate_lookup",
            authenticate=False,
        )
        self.assertEqual(response.status_code, 403)

    @patch("requests.get", side_effect=mocked_requests_get_candidates)
    def test_candidate_lookup_no_q(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/candidate_lookup",
            ContactViewSet,
            "candidate_lookup",
        )
        self.assertEqual(response.status_code, 400)

    @patch("requests.get", side_effect=mocked_requests_get_candidates)
    def test_candidate_lookup_happy_path(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/candidate_lookup?"
            "q=test&max_fecfile_results=5&max_fec_results=5&exclude_fec_ids=P60012143",
            ContactViewSet,
            "candidate_lookup",
        )
        expected_json = {
            "fec_api_candidates": [CANDIDATE_RESULTS[1]],
            "fecfile_candidates": [],
        }
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(str(response.content, encoding="utf8"), expected_json)

    def test_committee_lookup_no_auth(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/committee_lookup?q=test",
            ContactViewSet,
            "committee_lookup",
            authenticate=False,
        )
        self.assertEqual(response.status_code, 403)

    @patch("requests.get", side_effect=mocked_requests_get_committees)
    def test_committee_lookup_no_q(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/committee_lookup",
            ContactViewSet,
            "committee_lookup",
        )
        self.assertEqual(response.status_code, 400)

    @patch("requests.get", side_effect=mocked_requests_get_committees)
    def test_committee_lookup_happy_path(self, mock_get):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/committee_lookup?"
            "q=test&max_fecfile_results=5&max_fec_results=5",
            ContactViewSet,
            "committee_lookup",
        )
        expected_json = {
            "fec_api_committees": COMMITTEE_RESULTS,
            "fecfile_committees": [
                {
                    "deleted": None,
                    "committee_account_id": "11111111-2222-3333-4444-555555555555",
                    "id": "a03a141a-d2df-402c-93c6-e705ec6007f3",
                    "type": "COM",
                    "candidate_id": None,
                    "committee_id": "test_fec_id",
                    "name": "test name contains TestComName1",
                    "last_name": None,
                    "first_name": None,
                    "middle_name": None,
                    "prefix": None,
                    "suffix": None,
                    "street_1": "Street",
                    "street_2": None,
                    "city": "City",
                    "state": "State",
                    "zip": "12345678",
                    "employer": None,
                    "occupation": None,
                    "candidate_office": None,
                    "candidate_state": None,
                    "candidate_district": None,
                    "telephone": None,
                    "country": "Country",
                    "created": "2022-02-09T00:00:00Z",
                    "updated": "2022-02-09T00:00:00Z",
                }
            ],
        }
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(str(response.content, encoding="utf8"), expected_json)

    def test_individual_lookup_no_q(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/individual_lookup",
            ContactViewSet,
            "individual_lookup",
        )
        self.assertEqual(response.status_code, 400)

    def test_individual_lookup_happy_path(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/individual_lookup?q=Lastname&max_fecfile_results=5",
            ContactViewSet,
            "individual_lookup",
        )
        expected_json_fragment = '"last_name": "Lastname", "first_name": "Firstname"'
        self.assertEqual(response.status_code, 200)
        self.assertIn(expected_json_fragment, str(response.content, encoding="utf8"))

    def test_organization_lookup_no_q(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/organization_lookup",
            ContactViewSet,
            "organization_lookup",
        )
        self.assertEqual(response.status_code, 400)

    def test_organization_lookup_happy_path(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/organization_lookup?q=test&max_fecfile_results=5",
            ContactViewSet,
            "organization_lookup",
        )
        expected_json_fragment = '"name": "test name contains TestOrgName1"'
        self.assertEqual(response.status_code, 200)
        self.assertIn(expected_json_fragment, str(response.content, encoding="utf8"))

    def test_get_contact_id_no_fec_id(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/get_contact_id/",
            ContactViewSet,
            "get_contact_id",
        )
        self.assertEqual(response.status_code, 400)

    def test_get_contact_id_finds_contact(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/get_contact_id/?fec_id=test_fec_id",
            ContactViewSet,
            "get_contact_id",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, uuid.UUID("a03a141a-d2df-402c-93c6-e705ec6007f3"))

    def test_get_contact_id_no_match(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/get_contact_id/?fec_id=id_that_doesnt_exist",
            ContactViewSet,
            "get_contact_id",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, "")

    def test_get_committee_invalid(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/committee/",
            ContactViewSet,
            "committee",
        )
        self.assertEqual(response.status_code, 400)

    def test_get_committee(self):
        with patch("fecfiler.contacts.views.settings") as settings:
            settings.PRODUCTION_OPEN_FEC_API = "https://not-real.api/"
            settings.PRODUCTION_OPEN_FEC_API_KEY = "FAKE-KEY"
            expected_call = "https://not-real.api/committee/C12345678/"
            expected_params = {"api_key": "FAKE-KEY"}
            with patch("fecfiler.shared.utilities.requests") as mock_requests:
                mock_requests.get = Mock()
                mock_response = Mock()
                mock_response.json = Mock()
                mock_response.json.return_value = {"results": [{"name": "TEST"}]}
                mock_requests.get.return_value = mock_response
                response = self.send_viewset_get_request(
                    "/api/v1/contacts/committee/?committee_id=C12345678",
                    ContactViewSet,
                    "committee",
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn(expected_call, mock_requests.get.call_args[0])
                self.assertEqual(
                    mock_requests.get.call_args.kwargs["params"], expected_params
                )
                data = json.loads(str(response.content, encoding="utf8"))
                self.assertEqual(data["name"], "TEST")

    def test_restore_no_match(self):
        response = self.send_viewset_post_request(
            "/api/v1/contacts-deleted/restore",
            ["a5061946-0000-0000-82f6-f1782c333d70"],
            DeletedContactsViewSet,
            "restore",
        )
        self.assertEqual(response.status_code, 400)

    def test_restore(self):
        contact = Contact.objects.create(
            id="a5061946-0000-0000-82f6-f1782c333d70",
            type=ContactType.INDIVIDUAL,
            last_name="Last",
            first_name="First",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        contact.delete()
        deleted_contact = Contact.all_objects.get(
            id="a5061946-0000-0000-82f6-f1782c333d70"
        )
        self.assertIsNotNone(deleted_contact.deleted)
        response = self.send_viewset_post_request(
            "/api/v1/contacts-deleted/restore",
            ["a5061946-0000-0000-82f6-f1782c333d70"],
            DeletedContactsViewSet,
            "restore",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, ["a5061946-0000-0000-82f6-f1782c333d70"])

    def test_e2e_delete_all_contacts_requires_e2e_flag(self):
        active_contact, deleted_contact = self._create_active_and_deleted_contacts(
            self.default_committee.id
        )
        uri = "/api/v1/contacts/e2e-delete-all-contacts/"
        response = self.send_nonviewset_post_request(uri, {})

        self.assertEqual(response.status_code, 405)
        self.assertTrue(Contact.objects.filter(id=active_contact.id).exists())
        self.assertTrue(Contact.all_objects.filter(id=deleted_contact.id).exists())

    @tag("e2e")
    def test_e2e_delete_all_contacts(self):
        active_contact, deleted_contact = self._create_active_and_deleted_contacts(
            self.default_committee.id
        )
        expected_count = self._get_committee_contact_count(self.default_committee.id)
        response = self._post_e2e_delete_all_contacts()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"purged": expected_count})
        self._assert_committee_contacts_purged(
            self.default_committee.id, active_contact.id, deleted_contact.id
        )

    @tag("e2e")
    def test_e2e_delete_all_contacts_scoped_to_committee(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C00000002")
        other_active_contact, other_deleted_contact = (
            self._create_active_and_deleted_contacts(
                other_committee.id,
                active_first="Other",
                deleted_first="Other",
            )
        )
        active_contact, deleted_contact = self._create_active_and_deleted_contacts(
            self.default_committee.id,
            active_first="Primary",
            deleted_first="Primary",
        )
        expected_count = self._get_committee_contact_count(self.default_committee.id)
        response = self._post_e2e_delete_all_contacts()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"purged": expected_count})
        self._assert_committee_contacts_purged(
            self.default_committee.id, active_contact.id, deleted_contact.id
        )
        self.assertTrue(Contact.objects.filter(id=other_active_contact.id).exists())
        self.assertTrue(Contact.all_objects.filter(id=other_deleted_contact.id).exists())
        self.assertEqual(
            Contact.objects.filter(committee_account_id=other_committee.id).count(),
            1,
        )
        self.assertEqual(
            Contact.all_objects.filter(
                committee_account_id=self.default_committee.id
            ).count(),
            0,
        )

    @tag("e2e")
    def test_e2e_delete_all_contacts_no_contacts(self):
        empty_committee = CommitteeAccount.objects.create(committee_id="C00000003")
        expected_count = self._get_committee_contact_count(empty_committee.id)
        self.assertEqual(expected_count, 0)

        response = self._post_e2e_delete_all_contacts(committee=empty_committee)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"purged": 0})

    def test_update(self):
        contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name="Last",
            first_name="First",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        response = self.send_viewset_put_request(
            "/api/v1/contacts/{str(contact.id)}/",
            {
                "first_name": "Other",
                "last_name": "other",
                "street_1": "1",
                "city": "here",
                "zip": "1",
                "state": "MD",
                "country": "USA",
                "type": "IND",
            },
            ContactViewSet,
            "update",
            pk=contact.id,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["first_name"], "Other")

    def test_list_paginated(self):
        for i in range(10):
            create_test_individual_contact(
                f"last{i}", f"first{i}", "11111111-2222-3333-4444-555555555555"
            )
        response = self.send_viewset_get_request(
            "/api/v1/contacts?page=1",
            ContactViewSet,
            "list",
        )
        self.assertEqual(len(response.data["results"]), 10)

    def test_page_size_defaults_and_is_capped(self):
        pagination = ContactListPagination()
        self.assertEqual(pagination.get_page_size(SimpleNamespace(query_params={})), 10)
        self.assertEqual(
            pagination.get_page_size(
                SimpleNamespace(query_params={"page_size": "1000"})
            ),
            100,
        )

    def test_list_no_pagination(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts",
            ContactViewSet,
            "list",
        )
        response.data["results"]  # A non-paginated response will throw an error here
        self.assertEqual(len(response.data["results"]), 4)  # fixture count

    def test_duplicate_check_empty_query_params(self):
        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"results": []})

    def test_duplicate_check_candidate_id(self):
        contact = Contact.objects.create(
            type=ContactType.CANDIDATE,
            candidate_id="P12345678",
            last_name="CandidateLast",
            first_name="CandidateFirst",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?candidate_id=P12345678",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(contact.id))

    def test_duplicate_check_committee_id(self):
        contact = Contact.objects.create(
            type=ContactType.COMMITTEE,
            committee_id="C98765432",
            name="Test Committee",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?committee_id=C98765432",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(contact.id))

    def test_duplicate_check_organization_case_insensitive_and_type_scoped(self):
        org_contact = Contact.objects.create(
            type=ContactType.ORGANIZATION,
            name="Acme Corporation",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )

        Contact.objects.create(
            type=ContactType.COMMITTEE,
            committee_id="C11111111",
            name="Acme Corporation",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )

        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?name=acme%20CORPORATION",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(org_contact.id))

    def test_duplicate_check_individual_case_insensitive_and_type_scoped(self):
        ind_contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            first_name="Jane",
            last_name="McCammon",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        Contact.objects.create(
            type=ContactType.CANDIDATE,
            candidate_id="P87654321",
            first_name="Jane",
            last_name="McCammon",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )

        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?first_name=jAnE&last_name=mccammon",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(ind_contact.id))

    def test_duplicate_check_individual_missing_first_or_last_name(self):
        Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            first_name="Jane",
            last_name="McCammon",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )

        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?last_name=McCammon",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"results": []})

    def test_duplicate_check_max_results_limit(self):
        for _ in range(25):
            Contact.objects.create(
                type=ContactType.INDIVIDUAL,
                first_name="First",
                last_name="Last",
                committee_account_id="11111111-2222-3333-4444-555555555555",
            )

        response = self.send_viewset_get_request(
            "/api/v1/contacts/duplicate_check?first_name=First&last_name=Last",
            ContactViewSet,
            "duplicate_check",
        )
        self.assertEqual(response.status_code, 200)
        results = response.data["results"]

        # Verify that even though 25 matching records exist, only 20 are returned
        self.assertEqual(len(results), 20)

    def test_CRUD_committee_locked_list(self):
        main_committee = CommitteeAccount(
            committee_id="C43211234", id="33333333-2222-1111-2222-333333333333"
        )
        other_committee = CommitteeAccount(
            committee_id="C12344321", id="55555555-4444-3333-2222-111111111111"
        )

        main_committee.save()
        other_committee.save()

        for i in range(5):
            create_test_individual_contact(f"last{i}", f"first{i}", main_committee.id)
            create_test_individual_contact(f"last{i}", f"first{i}", other_committee.id)

        response = self.send_viewset_get_request(
            "/api/v1/contacts?page=1", ContactViewSet, "list", committee=main_committee
        )
        self.assertEqual(len(response.data["results"]), 5)

    def test_CRUD_committee_locked_update(self):
        main_committee = CommitteeAccount(
            committee_id="C43211234", id="33333333-2222-1111-2222-333333333333"
        )
        other_committee = CommitteeAccount(
            committee_id="C12344321", id="55555555-4444-3333-2222-111111111111"
        )

        main_committee.save()
        other_committee.save()

        contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name="Last",
            first_name="First",
            committee_account_id=main_committee.id,
        )
        response = self.send_viewset_put_request(
            f"/api/v1/contacts/{str(contact.id)}/",
            {
                "first_name": "Other",
                "last_name": "other",
                "street_1": "1",
                "city": "here",
                "zip": "1",
                "state": "MD",
                "country": "USA",
                "type": "IND",
            },
            ContactViewSet,
            "update",
            pk=contact.id,
            committee=other_committee,
        )

        self.assertEqual(response.status_code, 404)

    def test_update_locked_request(self):
        other_committee = CommitteeAccount.objects.create(committee_id="C09999999")
        other_contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name="Other",
            first_name="Committee",
            committee_account=other_committee,
        )
        own_contact = Contact.objects.create(
            type=ContactType.INDIVIDUAL,
            last_name="Own",
            first_name="Contact",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )

        response = self.send_viewset_put_request(
            f"/api/v1/contacts/{str(own_contact.id)}/",
            {
                "id": str(other_contact.id),
                "first_name": "Changed",
                "last_name": "Name",
                "street_1": "1",
                "city": "here",
                "zip": "1",
                "state": "MD",
                "country": "USA",
                "type": "IND",
            },
            ContactViewSet,
            "update",
            pk=own_contact.id,
        )
        self.assertEqual(response.status_code, 200)

        other_contact.refresh_from_db()
        self.assertEqual(other_contact.first_name, "Committee")
        self.assertEqual(other_contact.last_name, "Other")
        self.assertEqual(other_contact.committee_account_id, other_committee.id)

        own_contact.refresh_from_db()
        self.assertEqual(own_contact.first_name, "Changed")
        self.assertEqual(response.data["id"], str(own_contact.id))

    def test_update_contact(self):
        contact = Contact.objects.create(
            type=ContactType.COMMITTEE,
            name="Committee Contact",
            committee_id="C00123456",
            committee_account_id="11111111-2222-3333-4444-555555555555",
        )
        response = self.send_viewset_put_request(
            f"/api/v1/contacts/{str(contact.id)}/",
            {
                "id": str(contact.id),
                "type": "COM",
                "name": "Renamed Committee Contact",
                "committee_id": "C00123456",
                "street_1": "1",
                "city": "here",
                "zip": "1",
                "state": "MD",
                "country": "USA",
            },
            ContactViewSet,
            "update",
            pk=contact.id,
        )
        self.assertEqual(response.status_code, 200)
        contact.refresh_from_db()
        self.assertEqual(contact.name, "Renamed Committee Contact")
