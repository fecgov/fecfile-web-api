from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase

from fecfiler.transactions.aggregation import (
    process_aggregation_by_payee_candidate,
    process_aggregation_for_debts,
    process_aggregation_for_election,
    process_aggregation_for_entity,
    reaggregate_after_report_deletion,
    schedule_a_over_two_hundred_types,
    update_election_cycle_aggregates_for_transaction,
)
from fecfiler.committee_accounts.models import CommitteeAccount
from fecfiler.contacts.models import Contact, ContactType
from fecfiler.election_cycles.models import ElectionCycle
from fecfiler.transactions.models import Transaction
from fecfiler.transactions.schedule_a.models import ScheduleA
from fecfiler.transactions.schedule_b.models import ScheduleB


class AggregationDirectFunctionTestCase(TestCase):
    @patch("fecfiler.transactions.aggregation.ScheduleD.objects.bulk_update")
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_for_debts_returns_when_transaction_missing(
        self, filter_mock, bulk_update_mock
    ):
        first_qs = MagicMock()
        id_qs = MagicMock()
        id_qs.first.return_value = None
        first_qs.filter.return_value = id_qs
        filter_mock.return_value = first_qs

        process_aggregation_for_debts(MagicMock(id="txn-1", committee_account_id="c-1"))

        bulk_update_mock.assert_not_called()

    @patch("fecfiler.transactions.aggregation.ScheduleD.objects.bulk_update")
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_for_debts_returns_when_given_debt_missing(
        self, filter_mock, bulk_update_mock
    ):
        transaction = MagicMock()
        transaction.schedule_d = None
        transaction.debt = None

        first_qs = MagicMock()
        id_qs = MagicMock()
        id_qs.first.return_value = transaction
        first_qs.filter.return_value = id_qs
        filter_mock.return_value = first_qs

        process_aggregation_for_debts(MagicMock(id="txn-2", committee_account_id="c-1"))

        bulk_update_mock.assert_not_called()

    @patch("fecfiler.transactions.aggregation.ScheduleF.objects.bulk_update")
    @patch(
        "fecfiler.transactions.aggregation."
        "filter_queryset_for_previous_transactions_in_aggregation"
    )
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_by_payee_candidate_recalculates_from_earliest_date(
        self,
        filter_mock,
        previous_filter_mock,
        bulk_update_mock,
    ):
        instance = MagicMock(id="txn-1", committee_account_id="committee-1")

        current_transaction = MagicMock()
        current_transaction.id = "txn-1"
        current_transaction.date = date(2024, 2, 1)
        current_transaction.created = datetime(2024, 2, 1, 12, 0, 0)
        current_transaction.contact_2 = "contact-2"
        current_transaction.contact_2_id = "contact-2"
        current_transaction.aggregation_group = "GENERAL"
        current_transaction.schedule_f = MagicMock(general_election_year="2024")

        older_trans = MagicMock()
        older_trans.schedule_f = MagicMock(expenditure_amount=Decimal("10.00"))
        newer_trans = MagicMock()
        newer_trans.schedule_f = MagicMock(expenditure_amount=Decimal("20.00"))

        id_qs = MagicMock()
        id_qs.first.return_value = current_transaction

        committee_qs = MagicMock()
        shared_entity_qs = MagicMock()
        affected_qs = MagicMock()

        committee_qs.filter.return_value = shared_entity_qs
        shared_entity_qs.filter.return_value = affected_qs
        affected_qs.order_by.return_value = [older_trans, newer_trans]

        def filter_side_effect(*args, **kwargs):
            if kwargs == {"id": "txn-1"}:
                return id_qs
            if kwargs == {"committee_account_id": "committee-1"}:
                return committee_qs
            raise AssertionError(f"Unexpected filter call: {kwargs}")

        filter_mock.side_effect = filter_side_effect

        previous_qs = MagicMock()
        previous_qs.first.return_value = MagicMock(
            schedule_f=MagicMock(aggregate_general_elec_expended=Decimal("99.00"))
        )
        previous_filter_mock.return_value = previous_qs

        process_aggregation_by_payee_candidate(
            instance,
            old_snapshot={"date": date(2024, 1, 15)},
        )

        shared_entity_qs.filter.assert_called_once_with(date__gte=date(2024, 1, 15))
        self.assertEqual(
            older_trans.schedule_f.aggregate_general_elec_expended,
            Decimal("10.00"),
        )
        self.assertEqual(
            newer_trans.schedule_f.aggregate_general_elec_expended,
            Decimal("30.00"),
        )
        bulk_update_mock.assert_called_once()

    @patch("fecfiler.transactions.aggregation.Transaction.objects.bulk_update")
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_for_election_uses_null_state_filter(
        self, filter_mock, bulk_update_mock
    ):
        trans = MagicMock()
        trans.schedule_e = MagicMock(election_code="H2024")
        trans.contact_2 = MagicMock(
            candidate_office="H",
            candidate_state=None,
            candidate_district="01",
        )
        trans.committee_account_id = "committee-1"
        trans.aggregation_group = "INDEPENDENT_EXPENDITURE"
        trans.get_date.return_value = date(2024, 2, 1)

        first = MagicMock()
        first.election_agg = Decimal("5.00")
        annotated_qs = MagicMock()
        ordered_qs = MagicMock()
        filter_mock.return_value = annotated_qs
        annotated_qs.order_by.return_value = ordered_qs
        ordered_qs.annotate.return_value = [first]

        process_aggregation_for_election(trans)

        filter_kwargs = filter_mock.call_args.kwargs
        self.assertTrue(filter_kwargs["contact_2__candidate_state__isnull"])
        self.assertEqual(filter_kwargs["contact_2__candidate_district"], "01")
        self.assertEqual(first._calendar_ytd_per_election_office, Decimal("5.00"))
        bulk_update_mock.assert_called_once()

    @patch("fecfiler.transactions.aggregation.process_aggregation_for_entity_contact")
    def test_process_aggregation_for_entity_delegates(self, delegate_mock):
        transaction = MagicMock(
            committee_account_id="committee-1",
            aggregation_group="GENERAL",
            contact_1_id="contact-1",
        )

        process_aggregation_for_entity(transaction, earliest_date=date(2024, 3, 1))

        delegate_mock.assert_called_once_with(
            "committee-1",
            "GENERAL",
            "contact-1",
            date(2024, 3, 1),
        )

    @patch("fecfiler.transactions.aggregation.process_aggregation_for_entity_contact")
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_reaggregate_after_report_deletion_filters_contexts(
        self,
        filter_mock,
        entity_contact_mock,
    ):
        include_type = schedule_a_over_two_hundred_types[0]

        included = MagicMock(
            transaction_type_identifier=include_type,
            contact_1_id="contact-1",
            committee_account_id="committee-1",
            aggregation_group="GENERAL",
        )
        excluded_type = MagicMock(
            transaction_type_identifier="LOAN_BY_COMMITTEE",
            contact_1_id="contact-2",
            committee_account_id="committee-1",
            aggregation_group="GENERAL",
        )
        excluded_no_contact = MagicMock(
            transaction_type_identifier=include_type,
            contact_1_id=None,
            committee_account_id="committee-1",
            aggregation_group="GENERAL",
        )

        filter_mock.return_value = [included, excluded_type, excluded_no_contact]

        callback = reaggregate_after_report_deletion(MagicMock(id="r-1"))
        callback()

        entity_contact_mock.assert_called_once_with(
            "committee-1",
            "GENERAL",
            "contact-1",
        )

    @patch("fecfiler.transactions.aggregation.ScheduleF.objects.bulk_update")
    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_by_payee_candidate_returns_when_no_aggregation_group(
        self, filter_mock, bulk_update_mock
    ):
        transaction = MagicMock()
        transaction.aggregation_group = None

        id_qs = MagicMock()
        id_qs.first.return_value = transaction
        filter_mock.return_value = id_qs

        instance = MagicMock(id="txn-null-group", committee_account_id="committee-1")
        process_aggregation_by_payee_candidate(instance)

        bulk_update_mock.assert_not_called()

    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_for_entity_contact_returns_when_no_aggregation_group(
        self, filter_mock
    ):
        from fecfiler.transactions.aggregation import (
            process_aggregation_for_entity_contact,
        )

        process_aggregation_for_entity_contact(
            committee_account_id="committee-1",
            aggregation_group=None,
            contact_1_id="contact-1",
        )
        filter_mock.assert_not_called()

    @patch("fecfiler.transactions.aggregation.process_aggregation_for_entity_contact")
    def test_process_aggregation_for_entity_returns_when_no_aggregation_group(
        self, delegate_mock
    ):
        transaction = MagicMock(
            committee_account_id="committee-1",
            aggregation_group=None,
            contact_1_id="contact-1",
        )

        process_aggregation_for_entity(transaction)
        delegate_mock.assert_not_called()

    @patch("fecfiler.transactions.aggregation.Transaction.objects.filter")
    def test_process_aggregation_for_election_returns_when_aggregation_group_missing(
        self, filter_mock
    ):
        trans = MagicMock()
        trans.aggregation_group = None
        trans.schedule_e = MagicMock(election_code="H2024")
        trans.contact_2 = MagicMock(candidate_office="H")

        process_aggregation_for_election(trans)
        filter_mock.assert_not_called()

    def test_refund_pac_contribution_subtracts_from_election_cycle_aggregate(self):
        committee = CommitteeAccount.objects.create(committee_id="C00000099")
        pac_contact = Contact.objects.create(
            type=ContactType.COMMITTEE,
            name="Test PAC",
            committee_id="C00654321",
            committee_account_id=committee.id,
        )
        ElectionCycle.objects.create(
            committee_account=committee,
            office=ElectionCycle.Office.HOUSE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat("2025-01-01"),
            end_date=date.fromisoformat("2026-12-31"),
        )

        # Receipt of $1000 from PAC
        sa1 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-10"),
            contribution_amount=Decimal("1000.00"),
        )
        t_receipt_1 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="PAC_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=pac_contact.id,
            schedule_a_id=sa1.id,
        )

        # Refund of $250 to PAC -> subtracted from Schedule A aggregate ($750)
        sb1 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-15"),
            expenditure_amount=Decimal("250.00"),
            election_code="P2026",
        )
        t_refund = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_PAC_CONTRIBUTION",
            aggregation_group="GENERAL",
            contact_1_id=pac_contact.id,
            schedule_b_id=sb1.id,
        )

        # Subsequent receipt of $500 from same PAC -> $1000 - $250 + $500 = $1250
        sa2 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-20"),
            contribution_amount=Decimal("500.00"),
        )
        t_receipt_2 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="PAC_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=pac_contact.id,
            schedule_a_id=sa2.id,
        )

        # Void of -$250 refund -> reverses refund: $1250 - (-$250) = $1500
        sb2 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-25"),
            expenditure_amount=Decimal("-250.00"),
            expenditure_purpose_descrip="Void",
            election_code="P2026",
        )
        t_void = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_PAC_CONTRIBUTION_VOID",
            aggregation_group="GENERAL",
            contact_1_id=pac_contact.id,
            schedule_b_id=sb2.id,
        )

        update_election_cycle_aggregates_for_transaction(t_void)

        t_receipt_1.refresh_from_db()
        t_refund.refresh_from_db()
        t_receipt_2.refresh_from_db()
        t_void.refresh_from_db()

        self.assertEqual(t_receipt_1.entity_election_cycle_to_date, Decimal("1000.00"))
        self.assertEqual(t_refund.entity_election_cycle_to_date, Decimal("750.00"))
        self.assertEqual(t_receipt_2.entity_election_cycle_to_date, Decimal("1250.00"))
        self.assertEqual(t_void.entity_election_cycle_to_date, Decimal("1500.00"))

    def test_refund_party_contribution_subtracts_from_election_cycle_aggregate(self):
        committee = CommitteeAccount.objects.create(committee_id="C00000098")
        party_contact = Contact.objects.create(
            type=ContactType.COMMITTEE,
            name="Test Party Committee",
            committee_id="C00654322",
            committee_account_id=committee.id,
        )
        ElectionCycle.objects.create(
            committee_account=committee,
            office=ElectionCycle.Office.HOUSE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat("2025-01-01"),
            end_date=date.fromisoformat("2026-12-31"),
        )

        # Receipt of $1000 from Party
        sa1 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-10"),
            contribution_amount=Decimal("1000.00"),
        )
        t_receipt_1 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="PARTY_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=party_contact.id,
            schedule_a_id=sa1.id,
        )

        # Refund of $250 to Party -> subtracted from Schedule A aggregate ($750)
        sb1 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-15"),
            expenditure_amount=Decimal("250.00"),
            election_code="P2026",
        )
        t_refund = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_PARTY_CONTRIBUTION",
            aggregation_group="GENERAL",
            contact_1_id=party_contact.id,
            schedule_b_id=sb1.id,
        )

        # Subsequent receipt of $500 from same Party -> $1000 - $250 + $500 = $1250
        sa2 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-20"),
            contribution_amount=Decimal("500.00"),
        )
        t_receipt_2 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="PARTY_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=party_contact.id,
            schedule_a_id=sa2.id,
        )

        # Void of -$250 refund -> reverses refund: $1250 - (-$250) = $1500
        sb2 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-25"),
            expenditure_amount=Decimal("-250.00"),
            expenditure_purpose_descrip="Void",
            election_code="P2026",
        )
        t_void = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_PARTY_CONTRIBUTION_VOID",
            aggregation_group="GENERAL",
            contact_1_id=party_contact.id,
            schedule_b_id=sb2.id,
        )

        update_election_cycle_aggregates_for_transaction(t_void)

        t_receipt_1.refresh_from_db()
        t_refund.refresh_from_db()
        t_receipt_2.refresh_from_db()
        t_void.refresh_from_db()

        self.assertEqual(t_receipt_1.entity_election_cycle_to_date, Decimal("1000.00"))
        self.assertEqual(t_refund.entity_election_cycle_to_date, Decimal("750.00"))
        self.assertEqual(t_receipt_2.entity_election_cycle_to_date, Decimal("1250.00"))
        self.assertEqual(t_void.entity_election_cycle_to_date, Decimal("1500.00"))

    def test_refund_unregistered_org_subtracts_from_election_cycle_aggregate(self):
        committee = CommitteeAccount.objects.create(committee_id="C00000099")
        org_contact = Contact.objects.create(
            type=ContactType.ORGANIZATION,
            name="Test Unregistered Org",
            committee_account_id=committee.id,
        )
        ElectionCycle.objects.create(
            committee_account=committee,
            office=ElectionCycle.Office.HOUSE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat("2025-01-01"),
            end_date=date.fromisoformat("2026-12-31"),
        )

        # Receipt of $1000 from unregistered org
        sa1 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-10"),
            contribution_amount=Decimal("1000.00"),
        )
        t_receipt_1 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_a_id=sa1.id,
        )

        # Refund of $250 -> subtracted from Schedule A aggregate ($750)
        sb1 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-15"),
            expenditure_amount=Decimal("250.00"),
            election_code="P2026",
        )
        t_refund = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_b_id=sb1.id,
        )

        # Subsequent receipt of $500 -> $1000 - $250 + $500 = $1250
        sa2 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-20"),
            contribution_amount=Decimal("500.00"),
        )
        t_receipt_2 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="RECEIPT_FROM_UNREGISTERED_ORGANIZATION",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_a_id=sa2.id,
        )

        # Void of -$250 refund -> reverses refund: $1250 - (-$250) = $1500
        sb2 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-25"),
            expenditure_amount=Decimal("-250.00"),
            expenditure_purpose_descrip="Void",
            election_code="P2026",
        )
        t_void = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier=(
                "REFUND_RECEIPT_FROM_UNREGISTERED_ORGANIZATION_VOID"
            ),
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_b_id=sb2.id,
        )

        update_election_cycle_aggregates_for_transaction(t_void)

        t_receipt_1.refresh_from_db()
        t_refund.refresh_from_db()
        t_receipt_2.refresh_from_db()
        t_void.refresh_from_db()

        self.assertEqual(t_receipt_1.entity_election_cycle_to_date, Decimal("1000.00"))
        self.assertEqual(t_refund.entity_election_cycle_to_date, Decimal("750.00"))
        self.assertEqual(t_receipt_2.entity_election_cycle_to_date, Decimal("1250.00"))
        self.assertEqual(t_void.entity_election_cycle_to_date, Decimal("1500.00"))

    def test_refund_tribal_contribution_subtracts_from_election_cycle_aggregate(self):
        committee = CommitteeAccount.objects.create(committee_id="C00777777")
        org_contact = Contact.objects.create(
            type=ContactType.ORGANIZATION,
            name="Example Tribal Nation",
            committee_account_id=committee.id,
        )
        ElectionCycle.objects.create(
            committee_account=committee,
            office=ElectionCycle.Office.HOUSE,
            election_type=ElectionCycle.ElectionType.GENERAL,
            election_year="2026",
            start_date=date.fromisoformat("2025-01-01"),
            end_date=date.fromisoformat("2026-12-31"),
        )

        # Schedule A tribal receipt of $1000
        sa1 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-10"),
            contribution_amount=Decimal("1000.00"),
        )
        t_receipt_1 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="TRIBAL_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_a_id=sa1.id,
        )

        # Refund of $250 -> subtracted from Schedule A aggregate ($750)
        sb1 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-15"),
            expenditure_amount=Decimal("250.00"),
            election_code="P2026",
        )
        t_refund = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_TRIBAL_CONTRIBUTION",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_b_id=sb1.id,
        )

        # Subsequent receipt of $500 -> $1000 - $250 + $500 = $1250
        sa2 = ScheduleA.objects.create(
            contribution_date=date.fromisoformat("2026-01-20"),
            contribution_amount=Decimal("500.00"),
        )
        t_receipt_2 = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="TRIBAL_RECEIPT",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_a_id=sa2.id,
        )

        # Void of -$250 refund -> reverses refund: $1250 - (-$250) = $1500
        sb2 = ScheduleB.objects.create(
            expenditure_date=date.fromisoformat("2026-01-25"),
            expenditure_amount=Decimal("-250.00"),
            expenditure_purpose_descrip="Void",
            election_code="P2026",
        )
        t_void = Transaction.objects.create(
            committee_account_id=committee.id,
            transaction_type_identifier="REFUND_TRIBAL_CONTRIBUTION_VOID",
            aggregation_group="GENERAL",
            contact_1_id=org_contact.id,
            schedule_b_id=sb2.id,
        )

        update_election_cycle_aggregates_for_transaction(t_void)

        t_receipt_1.refresh_from_db()
        t_refund.refresh_from_db()
        t_receipt_2.refresh_from_db()
        t_void.refresh_from_db()

        self.assertEqual(t_receipt_1.entity_election_cycle_to_date, Decimal("1000.00"))
        self.assertEqual(t_refund.entity_election_cycle_to_date, Decimal("750.00"))
        self.assertEqual(t_receipt_2.entity_election_cycle_to_date, Decimal("1250.00"))
        self.assertEqual(t_void.entity_election_cycle_to_date, Decimal("1500.00"))
