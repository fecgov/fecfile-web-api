from unittest.mock import patch
from django.test import TestCase
from fecfiler.web_services.dot_fec.dot_fec_composer import (
    compose_dot_fec,
    add_row_to_content,
    compose_header,
)
from fecfiler.web_services.dot_fec.dot_fec_serializer import (
    serialize_instance,
    CRLF_STR,
    FS_STR,
)
from fecfiler.committee_accounts.models import CommitteeAccount
from fecfiler.reports.tests.utils import (
    create_form3x,
    create_form3,
    create_form99,
    create_report_memo,
)
from fecfiler.transactions.tests.utils import (
    create_schedule_a,
    create_schedule_b,
)
from fecfiler.contacts.tests.utils import (
    create_test_individual_contact,
    create_test_organization_contact,
    create_test_committee_contact,
)
from django.core.exceptions import ImproperlyConfigured
from datetime import datetime


class DotFECSerializerTestCase(TestCase):

    def setUp(self):
        self.committee = CommitteeAccount.objects.create(
            committee_id="C00000000", candidate_state="AK", candidate_district="00"
        )
        coverage_from = datetime.strptime("2024-01-01", "%Y-%m-%d")
        coverage_through = datetime.strptime("2024-02-01", "%Y-%m-%d")
        self.f3x = create_form3x(
            self.committee,
            coverage_from,
            coverage_through,
            {"L38_net_operating_expenditures_ytd": format(381.00, ".2f")},
        )
        self.f3 = create_form3(
            self.committee,
            datetime.strptime("2024-02-02", "%Y-%m-%d"),
            datetime.strptime("2024-02-29", "%Y-%m-%d"),
        )
        self.f99 = create_form99(
            self.committee,
            {
                "filing_frequency": "Q",
                "text_code": "ABC",
                "pdf_attachment": True,
                "message_text": "\nBEHOLD! A large text string\nwith new lines",
            },
        )
        self.contact_1 = create_test_individual_contact(
            "last name",
            "First name",
            self.committee.id,
            {
                "middle_name": "Middle Name",
                "prefix": "Mr.",
                "suffix": "Junior",
                "street_1": "1234 Street Rd",
                "street_2": "Apt 1",
                "city": "Phoenix",
                "state": "MD",
                "zip": "12345",
                "employer": "employer",
                "occupation": "occupation",
            },
        )

        self.committee_contact = create_test_committee_contact(
            "test committee name",
            "C00000000",
            self.committee.id,
            {
                "street_1": "5678 Another St",
                "street_2": "Suite 100",
                "city": "Phoenix",
                "state": "MD",
                "zip": "12345",
            },
        )

        self.transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            self.contact_1,
            datetime.strptime("2024-01-03", "%Y-%m-%d"),
            "1.00",
            "GENERAL",
        )
        self.transaction.add_to_report(self.f3x.id)
        self.transaction.save()
        self.report_level_memo = create_report_memo(
            self.committee,
            self.f3x,
            text4000="dahtest2",
        )

    def test_compose_dot_fec(self):
        with self.assertRaisesMessage(Exception, "header: 100000000 not found"):
            compose_dot_fec(100000000)

        file_content = compose_dot_fec(self.f3x.id)
        self.assertEqual(file_content.count(CRLF_STR), 3)

    def test_add_row_to_content(self):
        summary_row = serialize_instance("F3X", self.f3x)
        dot_fec_str = add_row_to_content(None, summary_row)
        self.assertEqual(dot_fec_str[-2:], CRLF_STR)
        transaction_row = serialize_instance("SchA", self.transaction)
        dot_fec_str = add_row_to_content(dot_fec_str, transaction_row)
        self.assertEqual(dot_fec_str[-2:], CRLF_STR)
        report_level_memo_row = serialize_instance("Text", self.report_level_memo)
        dot_fec_str = add_row_to_content(dot_fec_str, report_level_memo_row)
        self.assertEqual(dot_fec_str[-2:], CRLF_STR)
        split_dot_fec_str = dot_fec_str.split(CRLF_STR)
        self.assertEqual(split_dot_fec_str[0].split(FS_STR)[-1], "381.00")
        self.assertEqual(split_dot_fec_str[1].split(FS_STR)[0], "SA11AI")
        self.assertEqual(split_dot_fec_str[2].split(FS_STR)[-1], "dahtest2")

    def test_row_contains_aggregate(self):
        new_contact = create_test_individual_contact(
            "test last name", "test first name", self.committee.id
        )
        earlier_transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            new_contact,
            datetime.strptime("2024-01-03", "%Y-%m-%d"),
            "50.00",
            "GENERAL",
        )
        later_transaction = create_schedule_a(
            "INDIVIDUAL_RECEIPT",
            self.committee,
            new_contact,
            datetime.strptime("2024-01-04", "%Y-%m-%d"),
            "25.00",
            "GENERAL",
        )
        for transaction in [earlier_transaction, later_transaction]:
            transaction.add_to_report(self.f3x.id)
            transaction.save()

        later_transaction.refresh_from_db()
        transaction_row = serialize_instance("SchA", later_transaction)
        row_str = add_row_to_content("", transaction_row)
        self.assertIn("75.00", row_str)

    def test_f99(self):
        content = compose_dot_fec(self.f99.id)
        split_content = content.split(CRLF_STR)
        split_report_row = split_content[1].split(FS_STR)
        self.assertEqual(split_report_row[14], "ABC")
        self.assertEqual(split_report_row[15], "Q")
        self.assertEqual(split_report_row[16], "X")
        self.assertEqual(split_content[2], "[BEGINTEXT]")
        self.assertEqual(
            split_content[3],
            "\nBEHOLD! A large text string\nwith new lines",
        )
        self.assertEqual(split_content[4], "[ENDTEXT]")

    def test_f3(self):
        content = compose_dot_fec(self.f3.id)
        split_content = content.split(CRLF_STR)
        split_report_row = split_content[1].split(FS_STR)
        self.assertEqual(split_report_row[9], "AK")
        self.assertEqual(split_report_row[10], "00")

    def test_form3_unregistered_organization_in_kind_pair_is_in_dot_fec(self):
        organization = create_test_organization_contact(
            "Test Organization",
            self.committee.id,
            {
                "street_1": "123 Test St",
                "city": "Testville",
                "state": "MD",
                "zip": "12345",
            },
        )
        receipt = create_schedule_a(
            "IN_KIND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            self.committee,
            organization,
            "2024-02-05",
            "250.00",
            report=self.f3,
        )
        receipt.schedule_a.election_code = "G2024"
        receipt.schedule_a.save()

        expenditure = create_schedule_b(
            "IN_KIND_OUT_FROM_UNREGISTERED_ORGANIZATION",
            self.committee,
            organization,
            "2024-02-05",
            "250.00",
            "GENERAL_DISBURSEMENT",
            report=self.f3,
        )
        expenditure.parent_transaction = receipt
        expenditure.save()
        expenditure.schedule_b.election_code = "G2024"
        expenditure.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3.id).split(CRLF_STR)
            if row
        ]
        receipt_row = next(row for row in rows if row[2] == receipt.transaction_id)
        expenditure_row = next(
            row for row in rows if row[2] == expenditure.transaction_id
        )

        self.assertEqual(receipt_row[0], "SA11AI")
        self.assertEqual(receipt_row[17], "G2024")
        self.assertEqual(expenditure_row[0], "SB17")
        self.assertEqual(expenditure_row[17], "G2024")

    def test_form3_pac_refund_and_void_dot_fec_serialization(self):
        pac = create_test_committee_contact(
            "Test PAC",
            "C00654321",
            self.committee.id,
            {
                "street_1": "100 PAC Way",
                "street_2": "Suite 5",
                "city": "Washington",
                "state": "DC",
                "zip": "20001",
            },
        )
        refund = create_schedule_b(
            "REFUND_PAC_CONTRIBUTION",
            self.committee,
            pac,
            "2024-02-05",
            "50.00",
            "GENERAL",
            report=self.f3,
        )
        refund.schedule_b.election_code = "O2026"
        refund.schedule_b.election_other_description = "Special Caucus"
        refund.schedule_b.category_code = "001"
        refund.schedule_b.save()

        refund_void = create_schedule_b(
            "REFUND_PAC_CONTRIBUTION_VOID",
            self.committee,
            pac,
            "2024-02-06",
            "-50.00",
            "GENERAL",
            report=self.f3,
        )
        refund_void.schedule_b.election_code = "P2026"
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB20C")
        self.assertEqual(refund_row[5], "COM")
        self.assertEqual(refund_row[6], "Test PAC")
        self.assertEqual(refund_row[12], "100 PAC Way")
        self.assertEqual(refund_row[13], "Suite 5")
        self.assertEqual(refund_row[14], "Washington")
        self.assertEqual(refund_row[15], "DC")
        self.assertEqual(refund_row[16], "20001")
        self.assertEqual(refund_row[17], "O2026")
        self.assertEqual(refund_row[18], "Special Caucus")
        self.assertEqual(refund_row[19], "20240205")
        self.assertEqual(refund_row[20], "50.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[23], "001")
        self.assertEqual(refund_row[24], "C00654321")
        self.assertEqual(refund_row[25], "Test PAC")

        self.assertEqual(void_row[0], "SB20C")
        self.assertEqual(void_row[5], "COM")
        self.assertEqual(void_row[17], "P2026")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240206")
        self.assertEqual(void_row[20], "-50.00")
        self.assertEqual(void_row[22], "Void")
        self.assertEqual(void_row[24], "C00654321")
        self.assertEqual(void_row[25], "Test PAC")

    def test_form3x_pac_refund_and_void_dot_fec_serialization(self):
        pac = create_test_committee_contact(
            "F3X PAC",
            "C00765432",
            self.committee.id,
            {
                "street_1": "200 F3X Ave",
                "city": "Arlington",
                "state": "VA",
                "zip": "22201",
            },
        )
        refund = create_schedule_b(
            "REFUND_PAC_CONTRIBUTION",
            self.committee,
            pac,
            "2024-01-10",
            "75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void = create_schedule_b(
            "REFUND_PAC_CONTRIBUTION_VOID",
            self.committee,
            pac,
            "2024-01-11",
            "-75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3x.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB28C")
        self.assertEqual(refund_row[17], "")
        self.assertEqual(refund_row[18], "")
        self.assertEqual(refund_row[20], "75.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[24], "C00765432")
        self.assertEqual(refund_row[25], "F3X PAC")

        self.assertEqual(void_row[0], "SB28C")
        self.assertEqual(void_row[17], "")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[20], "-75.00")
        self.assertEqual(void_row[22], "Void")
        self.assertEqual(void_row[24], "C00765432")
        self.assertEqual(void_row[25], "F3X PAC")

    def test_form3_party_refund_and_void_dot_fec_serialization(self):
        party = create_test_committee_contact(
            "Test Party Committee",
            "C00654322",
            self.committee.id,
            {
                "street_1": "300 Party Blvd",
                "street_2": "Floor 2",
                "city": "Washington",
                "state": "DC",
                "zip": "20002",
            },
        )
        refund = create_schedule_b(
            "REFUND_PARTY_CONTRIBUTION",
            self.committee,
            party,
            "2024-02-05",
            "50.00",
            "GENERAL",
            report=self.f3,
        )
        refund.schedule_b.election_code = "O2026"
        refund.schedule_b.election_other_description = "Special Caucus"
        refund.schedule_b.category_code = "002"
        refund.schedule_b.save()

        refund_void = create_schedule_b(
            "REFUND_PARTY_CONTRIBUTION_VOID",
            self.committee,
            party,
            "2024-02-06",
            "-50.00",
            "GENERAL",
            report=self.f3,
        )
        refund_void.schedule_b.election_code = "P2026"
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB20B")
        self.assertEqual(refund_row[5], "COM")
        self.assertEqual(refund_row[6], "Test Party Committee")
        self.assertEqual(refund_row[12], "300 Party Blvd")
        self.assertEqual(refund_row[13], "Floor 2")
        self.assertEqual(refund_row[14], "Washington")
        self.assertEqual(refund_row[15], "DC")
        self.assertEqual(refund_row[16], "20002")
        self.assertEqual(refund_row[17], "O2026")
        self.assertEqual(refund_row[18], "Special Caucus")
        self.assertEqual(refund_row[19], "20240205")
        self.assertEqual(refund_row[20], "50.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[23], "002")
        self.assertEqual(refund_row[24], "C00654322")
        self.assertEqual(refund_row[25], "Test Party Committee")

        self.assertEqual(void_row[0], "SB20B")
        self.assertEqual(void_row[5], "COM")
        self.assertEqual(void_row[17], "P2026")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240206")
        self.assertEqual(void_row[20], "-50.00")
        self.assertEqual(void_row[22], "Void")
        self.assertEqual(void_row[24], "C00654322")
        self.assertEqual(void_row[25], "Test Party Committee")

    def test_form3x_party_refund_and_void_dot_fec_serialization(self):
        party = create_test_committee_contact(
            "F3X Party Committee",
            "C00765433",
            self.committee.id,
            {
                "street_1": "400 F3X St",
                "city": "Arlington",
                "state": "VA",
                "zip": "22202",
            },
        )
        refund = create_schedule_b(
            "REFUND_PARTY_CONTRIBUTION",
            self.committee,
            party,
            "2024-01-10",
            "75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void = create_schedule_b(
            "REFUND_PARTY_CONTRIBUTION_VOID",
            self.committee,
            party,
            "2024-01-11",
            "-75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3x.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB28B")
        self.assertEqual(refund_row[17], "")
        self.assertEqual(refund_row[18], "")
        self.assertEqual(refund_row[20], "75.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[24], "C00765433")
        self.assertEqual(refund_row[25], "F3X Party Committee")

        self.assertEqual(void_row[0], "SB28B")
        self.assertEqual(void_row[17], "")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[20], "-75.00")
        self.assertEqual(void_row[22], "Void")
        self.assertEqual(void_row[24], "C00765433")
        self.assertEqual(void_row[25], "F3X Party Committee")

    def test_form3_unregistered_org_refund_and_void_dot_fec_serialization(self):
        org = create_test_organization_contact(
            "Test Unregistered Org",
            self.committee.id,
            {
                "street_1": "100 Org Way",
                "street_2": "Suite 5",
                "city": "Washington",
                "state": "DC",
                "zip": "20001",
            },
        )
        refund = create_schedule_b(
            "REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            self.committee,
            org,
            "2024-02-05",
            "50.00",
            "GENERAL",
            report=self.f3,
        )
        refund.schedule_b.election_code = "O2026"
        refund.schedule_b.election_other_description = "Special Runoff"
        refund.schedule_b.category_code = "001"
        refund.schedule_b.save()

        refund_void = create_schedule_b(
            "REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION_VOID",
            self.committee,
            org,
            "2024-02-06",
            "-50.00",
            "GENERAL",
            report=self.f3,
        )
        refund_void.schedule_b.election_code = "P2026"
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB20A")
        self.assertEqual(refund_row[5], "ORG")
        self.assertEqual(refund_row[6], "Test Unregistered Org")
        self.assertEqual(refund_row[12], "100 Org Way")
        self.assertEqual(refund_row[13], "Suite 5")
        self.assertEqual(refund_row[14], "Washington")
        self.assertEqual(refund_row[15], "DC")
        self.assertEqual(refund_row[16], "20001")
        self.assertEqual(refund_row[17], "O2026")
        self.assertEqual(refund_row[18], "Special Runoff")
        self.assertEqual(refund_row[19], "20240205")
        self.assertEqual(refund_row[20], "50.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[23], "001")

        self.assertEqual(void_row[0], "SB20A")
        self.assertEqual(void_row[5], "ORG")
        self.assertEqual(void_row[6], "Test Unregistered Org")
        self.assertEqual(void_row[17], "P2026")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240206")
        self.assertEqual(void_row[20], "-50.00")
        self.assertEqual(void_row[22], "Void")

    def test_form3x_unregistered_org_refund_and_void_dot_fec_serialization(self):
        org = create_test_organization_contact(
            "F3X Unregistered Org",
            self.committee.id,
            {
                "street_1": "200 F3X Ave",
                "city": "Arlington",
                "state": "VA",
                "zip": "22201",
            },
        )
        refund = create_schedule_b(
            "REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            self.committee,
            org,
            "2024-01-10",
            "75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void = create_schedule_b(
            "REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION_VOID",
            self.committee,
            org,
            "2024-01-11",
            "-75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3x.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB28A")
        self.assertEqual(refund_row[5], "ORG")
        self.assertEqual(refund_row[6], "F3X Unregistered Org")
        self.assertEqual(refund_row[17], "")
        self.assertEqual(refund_row[18], "")
        self.assertEqual(refund_row[19], "20240110")
        self.assertEqual(refund_row[20], "75.00")

        self.assertEqual(void_row[0], "SB28A")
        self.assertEqual(void_row[5], "ORG")
        self.assertEqual(void_row[17], "")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240111")
        self.assertEqual(void_row[20], "-75.00")
        self.assertEqual(void_row[22], "Void")

    def test_form3_tribal_refund_and_void_dot_fec_serialization(self):
        org = create_test_organization_contact(
            "Test Tribal Nation",
            self.committee.id,
            {
                "street_1": "100 Tribal Way",
                "street_2": "Suite 5",
                "city": "Washington",
                "state": "DC",
                "zip": "20001",
            },
        )
        refund = create_schedule_b(
            "REFUND_TRIBAL_CONTRIBUTION",
            self.committee,
            org,
            "2024-02-05",
            "50.00",
            "GENERAL",
            report=self.f3,
        )
        refund.schedule_b.election_code = "O2026"
        refund.schedule_b.election_other_description = "Special Runoff"
        refund.schedule_b.category_code = "001"
        refund.schedule_b.save()

        refund_void = create_schedule_b(
            "REFUND_TRIBAL_CONTRIBUTION_VOID",
            self.committee,
            org,
            "2024-02-06",
            "-50.00",
            "GENERAL",
            report=self.f3,
        )
        refund_void.schedule_b.election_code = "P2026"
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB20A")
        self.assertEqual(refund_row[5], "ORG")
        self.assertEqual(refund_row[6], "Test Tribal Nation")
        self.assertEqual(refund_row[12], "100 Tribal Way")
        self.assertEqual(refund_row[13], "Suite 5")
        self.assertEqual(refund_row[14], "Washington")
        self.assertEqual(refund_row[15], "DC")
        self.assertEqual(refund_row[16], "20001")
        self.assertEqual(refund_row[17], "O2026")
        self.assertEqual(refund_row[18], "Special Runoff")
        self.assertEqual(refund_row[19], "20240205")
        self.assertEqual(refund_row[20], "50.00")
        self.assertEqual(refund_row[22], "")
        self.assertEqual(refund_row[23], "001")

        self.assertEqual(void_row[0], "SB20A")
        self.assertEqual(void_row[5], "ORG")
        self.assertEqual(void_row[6], "Test Tribal Nation")
        self.assertEqual(void_row[17], "P2026")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240206")
        self.assertEqual(void_row[20], "-50.00")
        self.assertEqual(void_row[22], "Void")

    def test_form3x_tribal_refund_and_void_dot_fec_serialization(self):
        org = create_test_organization_contact(
            "F3X Tribal Nation",
            self.committee.id,
            {
                "street_1": "200 F3X Tribal Ave",
                "city": "Arlington",
                "state": "VA",
                "zip": "22201",
            },
        )
        refund = create_schedule_b(
            "REFUND_TRIBAL_CONTRIBUTION",
            self.committee,
            org,
            "2024-01-10",
            "75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void = create_schedule_b(
            "REFUND_TRIBAL_CONTRIBUTION_VOID",
            self.committee,
            org,
            "2024-01-11",
            "-75.00",
            "GENERAL",
            report=self.f3x,
        )
        refund_void.schedule_b.expenditure_purpose_descrip = "Void"
        refund_void.schedule_b.save()

        rows = [
            row.split(FS_STR)
            for row in compose_dot_fec(self.f3x.id).split(CRLF_STR)
            if row
        ]
        refund_row = next(row for row in rows if row[2] == refund.transaction_id)
        void_row = next(row for row in rows if row[2] == refund_void.transaction_id)

        self.assertEqual(refund_row[0], "SB28A")
        self.assertEqual(refund_row[5], "ORG")
        self.assertEqual(refund_row[6], "F3X Tribal Nation")
        self.assertEqual(refund_row[17], "")
        self.assertEqual(refund_row[18], "")
        self.assertEqual(refund_row[19], "20240110")
        self.assertEqual(refund_row[20], "75.00")

        self.assertEqual(void_row[0], "SB28A")
        self.assertEqual(void_row[5], "ORG")
        self.assertEqual(void_row[17], "")
        self.assertEqual(void_row[18], "")
        self.assertEqual(void_row[19], "20240111")
        self.assertEqual(void_row[20], "-75.00")
        self.assertEqual(void_row[22], "Void")

    @patch("fecfiler.web_services.dot_fec.dot_fec_composer.FEC_FORMAT_VERSION", None)
    def test_missing_fec_format_version_raises_error(self):
        with self.assertRaises(ImproperlyConfigured) as cm:
            compose_header(self.f3x.id)
        self.assertIn("FEC_FORMAT_VERSION is not set", str(cm.exception))
