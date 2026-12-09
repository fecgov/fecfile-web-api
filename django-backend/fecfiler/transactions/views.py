from django.db import transaction as db_transaction, models
from rest_framework import pagination
from rest_framework.filters import OrderingFilter

from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.viewsets import ModelViewSet
from datetime import datetime
from django.db.models import Q
from fecfiler.transactions.transaction_dependencies import (
    update_dependent_children,
    update_dependent_parent_purpose_description_if_needed,
)
from fecfiler.committee_accounts.views import CommitteeOwnedViewMixin
from fecfiler.transactions.models import (
    Transaction,
    SCHEDULE_TO_TABLE,
    Schedule,
)
from fecfiler.transactions.serializers import (
    TransactionSerializer,
    TransactionListSerializer,
    SCHEDULE_SERIALIZERS,
)
from fecfiler.transactions.utils_aggregation_prep import (
    create_old_snapshot,
    calculate_effective_amount,
)
from fecfiler.transactions.aggregation import (
    get_election_cycle_for_date,
    process_aggregation_for_entity_contact,
    process_aggregation_for_election,
    update_election_cycle_aggregates_for_transaction,
)
from fecfiler.settings import ENABLE_FORM_3
from fecfiler.reports.models import Report
from fecfiler.contacts.shared_models import CandidateOffice
from fecfiler.contacts.serializers import create_or_update_contact
from fecfiler.transactions.schedule_c.views import save_hook as schedule_c_save_hook
from fecfiler.transactions.schedule_c2.views import save_hook as schedule_c2_save_hook
from fecfiler.transactions.schedule_d.views import save_hook as schedule_d_save_hook
import structlog

import os
import psycopg

logger = structlog.get_logger(__name__)


class TransactionListPagination(pagination.PageNumberPagination):
    page_size = 5
    page_size_query_param = "page_size"
    max_page_size = 20


class TransactionOrderingFilter(OrderingFilter):
    def get_ordering(self, request, queryset, view):
        ordering_query_param = request.query_params.get(self.ordering_param)
        ordering_fields = getattr(view, "ordering_fields", [])

        if ordering_query_param:
            fields = [param.strip() for param in ordering_query_param.split(",")]
            ordering = []
            for field in fields:
                if field.strip("-") in ordering_fields:
                    if field == "-memo_code" and not (
                        queryset.filter(memo_code=True).exists()
                        and queryset.exclude(memo_code=True).exists()
                    ):
                        field = "memo_code"
                    ordering.append(field)
            if ordering:
                return ordering

        return self.get_default_ordering(view)

    def filter_queryset(self, request, queryset, view):
        ordering = self.get_ordering(request, queryset, view)
        if ordering:
            return queryset.order_by(*ordering)
        return queryset


class TransactionViewSet(CommitteeOwnedViewMixin, ModelViewSet):
    serializer_class = TransactionSerializer
    pagination_class = TransactionListPagination
    filter_backends = [TransactionOrderingFilter]
    ordering_fields = [
        "line_label",
        "created",
        "transaction_type_identifier",
        "memo_code",
        "name",
        "date",
        "amount",
        "aggregate",
        "balance",
        "back_reference_tran_id_number",
        "form_type",
        "report_code_label",
    ]
    ordering = ["-created"]
    queryset = Transaction.objects

    def get_serializer_class(self):
        if self.action == "list":
            return TransactionListSerializer
        return TransactionSerializer

    def get_queryset(self):
        report_type = self.request.query_params.get("report_type")
        report_code_label = self.request.query_params.get("report_code_label")
        schedule_filters = self.request.query_params.get("schedules")
        schedules_to_include = schedule_filters.split(",") if schedule_filters else []

        queryset = Transaction.objects.get_list_queryset(
            self.get_committee_uuid(),
            schedules_to_include,
            report_type,
            report_code_label,
        )

        report_id = (
            (
                self.request.query_params.get("report_id")
                or self.request.data.get("report_id")
            )
            if self.request
            else None
        )
        queryset = queryset.filter(reports__id=report_id) if report_id else queryset

        if schedules_to_include:
            queryset = queryset.filter(
                schedule__in=[
                    Schedule[schedule].value for schedule in schedules_to_include
                ]
            )

        # Guarantors
        parent_id = self.request.query_params.get("parent")
        if parent_id:
            queryset = queryset.filter(parent_transaction_id=parent_id)

        # List of transactions by contact
        contact_id = self.request.query_params.get("contact")
        if contact_id:
            queryset = queryset.filter(
                Q(contact_1=contact_id)
                | Q(contact_2=contact_id)
                | Q(contact_3=contact_id)
                | Q(contact_4=contact_id)
                | Q(contact_5=contact_id)
            )

        return queryset

    # @action(detail=False, methods=["get"], url_path=r"list/unassociated")
    def list_unassociated_transactions(self, request, *args, **kwargs):
        if "page" not in request.query_params or request.query_params["page"] is None:
            return Response("page is required", status=400)

        queryset = self.filter_queryset(self.get_queryset())

        # __isnull evaluates to true when no many-to-many relationships exist
        queryset = queryset.filter(reports__isnull=True)

        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    def create(self, request, *args, **kwargs):
        with db_transaction.atomic():
            saved_transaction = self.save_transaction(request.data, request)
            logger.info(f"Created new transaction: {saved_transaction.id}")
            update_dependent_parent_purpose_description_if_needed(saved_transaction)
        return Response(saved_transaction.id)

    def update(self, request, *args, **kwargs):
        with db_transaction.atomic():
            instance = self.get_object()
            transaction_id = request.data.get("id")
            if transaction_id is not None and transaction_id != str(instance.id):
                return Response(status=400)

            saved_transaction = self.save_transaction(
                request.data, request, instance=instance
            )
            update_dependent_parent_purpose_description_if_needed(saved_transaction)
        return Response(saved_transaction.id)

    def destroy(self, request, *args, **kwargs):
        # capture copy of transaction before deletion to use in update_dependent_parent
        transaction = self.get_object()
        with db_transaction.atomic():
            response = super().destroy(request, *args, **kwargs)
            # update parents that depend on this transaction
            update_dependent_parent_purpose_description_if_needed(transaction)

            Report.mark_calculations_dirty(
                Report.objects.filter(committee_account_id=self.get_committee_uuid())
            )
            # Recalculate election cycle aggregation after deletion
            if ENABLE_FORM_3:
                update_election_cycle_aggregates_for_transaction(transaction)
        return response

    def partial_update(self, request, pk=None):
        response = {"message": "Update function is not offered in this path."}
        return Response(response, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        return response

    @action(detail=False, methods=["put"], url_path=r"multisave/reattribution")
    def save_reatt_redes_transactions(self, request):
        with db_transaction.atomic():
            if request.data[0].get("id", None) is not None:
                saved_data = [
                    self.save_transaction(data, request) for data in request.data
                ]
            else:
                reatt_redes = self.save_transaction(request.data[0], request)
                request.data[1]["reatt_redes"] = reatt_redes
                request.data[1]["reatt_redes_id"] = reatt_redes.id
                child = request.data[1].get("children", [])[0]
                child[" "] = reatt_redes
                child["reatt_redes_id"] = reatt_redes.id
                request.data[1]["children"] = [child]
                to = self.save_transaction(request.data[1], request)
                saved_data = [reatt_redes, to]
        ids = []
        for data in saved_data:
            ids.append(data.id)
        return Response(ids)

    @action(detail=True, methods=["put"], url_path="update-itemization-aggregation")
    def update_itemization_aggregation(self, request, pk=None):

        transaction: Transaction = self.get_object()
        transaction_data = self.get_serializer(transaction).data
        transaction_data["report_ids"] = [
            str(rep_id) for rep_id in transaction.reports.values_list("id", flat=True)
        ]

        allowed_fields = [
            "force_itemized",
            "force_unaggregated",
            "schedule_id",
            "schema_name",
        ]
        for field in allowed_fields:
            if field in request.data:
                transaction_data[field] = request.data[field]

        with db_transaction.atomic():
            self.save_transaction(transaction_data, request)

        return Response(transaction.id)

    @action(detail=False, methods=["post"], url_path=r"add-to-report")
    def add_transaction_to_report(self, request):
        committee_uuid = request.session["committee_uuid"]
        try:
            report = Report.objects.get(
                id=request.data.get("report_id"),
                committee_account_id=committee_uuid,
            )
        except Report.DoesNotExist:
            return Response("No report matching id provided", status=404)

        try:
            transaction = Transaction.objects.get(
                id=request.data.get("transaction_id"),
                committee_account_id=committee_uuid,
            )
            transactions = transaction.get_transaction_family()
            for t in transactions:
                t.add_to_report(report.id)
        except Transaction.DoesNotExist:
            return Response("No transaction matching id provided", status=404)

        return Response(f"Transaction(s) added to report: {[x.id for x in transactions]}")

    @action(detail=False, methods=["post"], url_path=r"remove-from-report")
    def remove_transaction_from_report(self, request):
        committee_uuid = request.session["committee_uuid"]
        try:
            report = Report.objects.get(
                id=request.data.get("report_id"),
                committee_account_id=committee_uuid,
            )
        except Report.DoesNotExist:
            return Response("No report matching id provided", status=404)

        try:
            transaction = Transaction.objects.get(
                id=request.data.get("transaction_id"),
                committee_account_id=committee_uuid,
            )
        except Transaction.DoesNotExist:
            return Response("No transaction matching id provided", status=404)

        transaction.remove_from_report(report.id)

        return Response("Transaction removed from report")

    @action(detail=False, methods=["get"], url_path=r"previous/entity")
    def previous_transaction_by_entity(self, request):
        contact_1_id = request.query_params["contact_1_id"]
        if (
            not contact_1_id
            or not request.query_params.get("date")
            or not request.query_params.get("aggregation_group")
        ):
            return Response(
                "contact_1_id, date, and aggregation_group are required.",
                status=status.HTTP_400_BAD_REQUEST,
            )

        filters = Q(contact_1_id=contact_1_id)

        return self.find_and_process_previous(request, filters)

    @action(detail=False, methods=["get"], url_path=r"previous/election")
    def previous_transaction_by_election(self, request):
        try:
            election_code = request.query_params["election_code"]
            office = request.query_params["candidate_office"]
            state = request.query_params.get("candidate_state")
            district = request.query_params.get("candidate_district")

            if office != CandidateOffice.PRESIDENTIAL and not state:
                raise ValueError("State required for non-presidential.")
            if office == CandidateOffice.HOUSE and not district:
                raise ValueError("District required for House.")

            if (
                not election_code
                or not request.query_params.get("date")
                or not request.query_params.get("aggregation_group")
            ):
                return Response(
                    "election_code, date, and aggregation_group are required",
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except ValueError:
            return Response(
                "election_code, date, and aggregation_group are required",
                status=status.HTTP_400_BAD_REQUEST,
            )

        filters = Q(
            schedule_e__election_code=election_code, contact_2__candidate_office=office
        )
        if state:
            filters &= Q(contact_2__candidate_state=state)
        if district:
            filters &= Q(contact_2__candidate_district=district)

        return self.find_and_process_previous(request, filters)

    @action(detail=False, methods=["get"], url_path=r"previous/payee-candidate")
    def previous_transaction_by_payee_candidate(self, request):
        contact_2_id = request.query_params["contact_2_id"]
        gen_election_year = request.query_params["general_election_year"]

        if (
            not contact_2_id
            or not gen_election_year
            or not request.query_params.get("date")
            or not request.query_params.get("aggregation_group")
        ):
            return Response(
                """
                contact_2_id, general_election_year, date,
                    and aggregation_group required.
                """,
                status=status.HTTP_400_BAD_REQUEST,
            )

        filters = Q(
            contact_2_id=contact_2_id, schedule_f__general_election_year=gen_election_year
        )

        return self.find_and_process_previous(request, filters)

    @action(detail=False, methods=["get"], url_path=r"previous/entity-election-cycle")
    def previous_transaction_by_entity_election_cycle(self, request):
        contact_1_id = request.query_params["contact_1_id"]
        if (
            not contact_1_id
            or not request.query_params.get("date")
            or not request.query_params.get("aggregation_group")
        ):
            return Response(
                "contact_1_id, date, and aggregation_group are required.",
                status=status.HTTP_400_BAD_REQUEST,
            )

        committee_uuid = self.get_committee_uuid()
        try:
            target_date = datetime.fromisoformat(request.query_params["date"])
        except (ValueError, TypeError):
            return Response("Invalid date format", status=status.HTTP_400_BAD_REQUEST)

        election_cycle = get_election_cycle_for_date(
            committee_uuid,
            target_date,
        )

        if not election_cycle:
            return Response(
                {
                    "aggregate": 0,
                    "calendar_ytd_per_election_office": 0,
                    "aggregate_general_elec_expended": 0,
                    "entity_election_cycle_to_date": 0,
                    "message": "No election cycles found.",
                },
            )

        filters = Q(
            contact_1_id=contact_1_id,
            date__gte=election_cycle.start_date,
            date__lte=election_cycle.end_date,
        )

        return self.find_and_process_previous(
            request, filters, start_of_year_filter=False
        )

    def find_and_process_previous(
        self, request, extra_filters, start_of_year_filter=True
    ):
        transaction_id = request.query_params.get("transaction_id")
        committee_uuid = self.get_committee_uuid()

        try:
            target_date = datetime.fromisoformat(request.query_params["date"])
            start_of_year = target_date.replace(month=1, day=1)
        except (ValueError, TypeError):
            return Response("Invalid date format", status=status.HTTP_400_BAD_REQUEST)

        aggregation_group = request.query_params["aggregation_group"]
        target_created = datetime.max
        original_transaction = None

        if transaction_id:
            try:
                original_transaction = Transaction.objects.get_previous_queryset().get(
                    id=transaction_id, committee_account_id=committee_uuid
                )
                target_created = original_transaction.created
            except Transaction.DoesNotExist:
                return Response(
                    f"Transaction with id {transaction_id} not found.",
                    status=status.HTTP_400_BAD_REQUEST,
                )

        qs = Transaction.objects.get_previous_queryset().filter(
            committee_account_id=committee_uuid,
            aggregation_group=aggregation_group,
        )

        if start_of_year_filter:
            qs = qs.filter(date__gte=start_of_year)

        if transaction_id:
            qs = qs.exclude(id=transaction_id)

        time_filter = Q(date__lt=target_date) | Q(
            date=target_date, created__lt=target_created
        )

        previous_transaction = (
            qs.filter(extra_filters)
            .filter(time_filter)
            .order_by("-date", "-created")
            .first()
        )

        if not previous_transaction:
            return Response(
                {
                    "aggregate": 0,
                    "calendar_ytd_per_election_office": 0,
                    "aggregate_general_elec_expended": 0,
                    "entity_election_cycle_to_date": 0,
                    "message": "No previous transaction found.",
                },
            )

        if original_transaction and (
            original_transaction.date < previous_transaction.date
            or (
                original_transaction.date == previous_transaction.date
                and original_transaction.created < previous_transaction.created
            )
        ):
            self.adjust_running_totals(previous_transaction, original_transaction)

        return Response(
            {
                "aggregate": (
                    previous_transaction.aggregate
                    if previous_transaction.aggregate is not None
                    else 0
                ),
                "calendar_ytd_per_election_office": (
                    previous_transaction.calendar_ytd_per_election_office
                    if previous_transaction.calendar_ytd_per_election_office is not None
                    else 0
                ),
                "aggregate_general_elec_expended": (
                    previous_transaction.schedule_f.aggregate_general_elec_expended
                    if getattr(previous_transaction, "schedule_f", None)
                    else 0
                ),
                "entity_election_cycle_to_date": (
                    previous_transaction.entity_election_cycle_to_date
                    if previous_transaction.entity_election_cycle_to_date is not None
                    else 0
                ),
            }
        )

    def adjust_running_totals(self, target: Transaction, source: Transaction):
        amount = source.amount

        if target.aggregate is not None:
            target.aggregate -= amount

        if target.entity_election_cycle_to_date is not None:
            target.entity_election_cycle_to_date -= amount

        if target.calendar_ytd_per_election_office is not None:
            target.calendar_ytd_per_election_office -= amount

        if getattr(target, "schedule_f", None) and getattr(source, "schedule_f", None):
            if (
                target.schedule_f.aggregate_general_elec_expended is not None
                and source.schedule_f.general_election_year
                == target.schedule_f.general_election_year
            ):
                target.schedule_f.aggregate_general_elec_expended -= amount

    def get_child_instance(self, child_id, committee_id):
        # ensure that child transaction belongs to this committee
        child_instance = (
            Transaction.objects.select_related(
                "schedule_a", "schedule_b", "schedule_e", "contact_2"
            )
            .filter(id=child_id, committee_account_id=committee_id)
            .first()
        )
        if child_instance is None:
            raise ValidationError({"children": ["Invalid child_id or child"]})
        return child_instance

    def save_transaction(self, transaction_data, request, instance=None):
        committee_id = request.session["committee_uuid"]
        children = transaction_data.pop("children", [])
        schedule = transaction_data.get("schedule_id")
        transaction_data["parent_transaction"] = transaction_data.get(
            "parent_transaction_id", None
        )
        transaction_data["debt"] = transaction_data.get("debt_id", None)
        transaction_data["loan"] = transaction_data.get("loan_id", None)
        transaction_data["reatt_redes"] = transaction_data.get("reatt_redes_id", None)

        # Track original instance for aggregation
        original_instance = None

        is_existing = "id" in transaction_data
        old_snapshot = None  # Initialize early

        if is_existing:
            original_instance = instance or Transaction.objects.get(
                pk=transaction_data["id"], committee_account=committee_id
            )
            if original_instance is not None:
                # Capture old_snapshot IMMEDIATELY after loading, before serializer
                # modifies it
                if schedule in ["A", "B", "F"]:
                    eff = calculate_effective_amount(original_instance)
                    old_snapshot = create_old_snapshot(original_instance, eff)

            transaction_serializer = TransactionSerializer(
                original_instance,
                data=transaction_data,
                context={"request": request},
            )
            schedule_serializer = SCHEDULE_SERIALIZERS.get(schedule)(
                original_instance.get_schedule(), data=transaction_data
            )
        else:
            transaction_serializer = TransactionSerializer(
                data=transaction_data, context={"request": request}
            )
            schedule_serializer = SCHEDULE_SERIALIZERS.get(schedule)(
                data=transaction_data, context={"request": request}
            )

        contact_instances = {
            contact_key: create_or_update_contact(
                transaction_data, contact_key, committee_id
            )
            for contact_key in [
                "contact_1",
                "contact_2",
                "contact_3",
                "contact_4",
                "contact_5",
            ]
            if contact_key in transaction_data
        }

        transaction_serializer.is_valid(raise_exception=True)
        schedule_serializer.is_valid(raise_exception=True)

        schedule_instance = schedule_serializer.save()

        # Store old_snapshot on transaction instance so model.save() can access it
        if old_snapshot and original_instance:
            original_instance._passed_old_snapshot = old_snapshot

        # Pass old_snapshot to transaction.save() via kwargs (for schedules A, B, F)
        save_kwargs = {
            SCHEDULE_TO_TABLE[Schedule.__dict__[schedule]]: schedule_instance,
            **contact_instances,
        }

        transaction_instance = transaction_serializer.save(**save_kwargs)
        update_election_cycle_aggregates_on_transaction_save_if_needed(
            transaction_instance, **save_kwargs
        )

        # Link the transaction to all the reports it references in report_ids
        report_ids = transaction_data.get("report_ids", [])
        transaction_instance.set_reports(report_ids)

        # handle loans and debts
        if transaction_instance.schedule_c or transaction_instance.schedule_d:
            reports = Report.objects.filter(id__in=report_ids)
            coverage_through_date = None
            coverage_from_date = None

            for report in reports:
                if transaction_instance.schedule_c and report.coverage_through_date:
                    coverage_through_date = report.coverage_through_date

                if transaction_instance.schedule_d and report.coverage_from_date:
                    coverage_from_date = report.coverage_from_date

            if coverage_through_date:
                schedule_instance.report_coverage_through_date = coverage_through_date
                schedule_instance.save(update_fields=["report_coverage_through_date"])
            elif coverage_from_date:
                schedule_instance.report_coverage_from_date = coverage_from_date
                schedule_instance.save(update_fields=["report_coverage_from_date"])

        Report.mark_calculations_dirty(
            Report.objects.filter(committee_account_id=committee_id)
        )
        logger.info(
            f"Transaction {transaction_instance.id} "
            f"linked to report(s): {', '.join(report_ids)}"
        )

        get_save_hook(transaction_instance)(
            transaction_instance,
            is_existing,
        )

        # Batch child transaction saves to trigger aggregation only once
        child_instances_to_aggregate = []

        for child_transaction_data in children:
            if type(child_transaction_data) is str:
                child_id = child_transaction_data
                child_instance = self.get_child_instance(child_id, committee_id)

                # Capture old state BEFORE updating
                old_snapshot = None
                if child_instance.get_schedule_name() in [
                    Schedule.A,
                    Schedule.B,
                    Schedule.E,
                ]:
                    eff = calculate_effective_amount(child_instance)
                    old_snapshot = create_old_snapshot(child_instance, eff)

                # Update parent and skip aggregation during save
                child_instance.parent_transaction_id = transaction_instance.id
                child_instance._skip_aggregation = True
                if old_snapshot:
                    child_instance._passed_old_snapshot = old_snapshot
                child_instance.save()

                # Track child for post-save aggregation
                if child_instance.get_schedule_name() in [
                    Schedule.A,
                    Schedule.B,
                    Schedule.E,
                ]:
                    child_instances_to_aggregate.append(child_instance)
            else:
                child_id = child_transaction_data.get("id")
                if child_id:
                    # check that it belongs to this committee
                    self.get_child_instance(child_id, committee_id)

                child_transaction_data["parent_transaction_id"] = transaction_instance.id
                child_transaction_data.pop("parent_transaction", None)
                if child_transaction_data.get("use_parent_contact", None):
                    child_transaction_data["contact_1_id"] = (
                        transaction_instance.contact_1_id
                    )
                    del child_transaction_data["contact_1"]

                self.save_transaction(child_transaction_data, request)

        # Trigger aggregation once for all child transactions
        if child_instances_to_aggregate:
            # Group children by aggregation context to minimize redundant work
            aggregation_contexts = set()
            for child in child_instances_to_aggregate:
                schedule = child.get_schedule_name()
                if schedule in [Schedule.A, Schedule.B]:
                    context = (
                        schedule,
                        child.committee_account_id,
                        child.aggregation_group,
                        child.contact_1_id,
                    )
                    aggregation_contexts.add(context)
                    if ENABLE_FORM_3:
                        update_election_cycle_aggregates_for_transaction(
                            child, getattr(child, "_passed_old_snapshot", None)
                        )
                elif schedule == Schedule.E:
                    context = (schedule, child.id)
                    aggregation_contexts.add(context)

            # Execute aggregation once per unique context
            for context in aggregation_contexts:
                if context[0] in [Schedule.A, Schedule.B]:
                    _, committee_id, agg_group, contact_id = context
                    process_aggregation_for_entity_contact(
                        committee_id, agg_group, contact_id
                    )
                elif context[0] == Schedule.E:
                    # Find a representative child for this context
                    child = next(
                        c for c in child_instances_to_aggregate if c.id == context[1]
                    )
                    process_aggregation_for_election(child)

        # trigger updates to transactions with fields that depend on this one
        update_dependent_children(transaction_instance)
        delete_carried_forward_loans_if_needed(transaction_instance, committee_id)
        delete_carried_forward_debts_if_needed(transaction_instance, committee_id)

        return self.queryset.get(id=transaction_instance.id)


def noop(transaction, is_existing):
    pass


def get_save_hook(transaction: Transaction):
    schedule_name = transaction.get_schedule_name()
    hooks = {
        Schedule.C: schedule_c_save_hook,
        Schedule.C2: schedule_c2_save_hook,
        Schedule.D: schedule_d_save_hook,
    }
    return hooks.get(schedule_name, noop)


def stringify_queryset(qs):
    database_uri = os.environ.get("DATABASE_URL")
    if not database_uri:
        logger.error("""Environment variable DATABASE_URL not found.
            Please check your settings and try again""")
        exit(1)
    logger.info("Testing connection...")
    conn = psycopg.connect(database_uri)
    sql, params = qs.query.sql_with_params()
    with conn.cursor() as cursor:
        s = cursor.mogrify(sql, params)
    conn.close()
    return s


def delete_carried_forward_loans_if_needed(transaction: Transaction, committee_id):
    if transaction.is_loan_repayment() is True:
        current_loan = Transaction.objects.get(pk=transaction.loan_id)
        current_loan_balance = current_loan.loan_balance
        original_loan_id = current_loan.loan_id or current_loan.id
        if current_loan_balance == 0:
            current_report = transaction.reports.filter(
                Q(form_3x__isnull=False) | Q(form_3__isnull=False)
            ).first()
            future_reports = current_report.get_future_reports()
            transactions_to_delete = list(
                Transaction.objects.filter(
                    loan_id=original_loan_id,
                    reports__id__in=models.Subquery(future_reports.values("id")),
                )
            )
            for transaction_to_delete in transactions_to_delete:
                transaction_to_delete.delete()


def delete_carried_forward_debts_if_needed(transaction: Transaction, committee_id):
    if transaction.is_debt_repayment() is True:
        current_debt = Transaction.objects.get(pk=transaction.debt_id)
        current_debt_balance = current_debt.balance_at_close
        original_debt_id = current_debt.debt_id or current_debt.id
        if current_debt_balance == 0:
            current_report = transaction.reports.filter(
                Q(form_3x__isnull=False) | Q(form_3__isnull=False)
            ).first()
            future_reports = current_report.get_future_reports()
            transactions_to_delete = list(
                Transaction.objects.filter(
                    debt_id=original_debt_id,
                    reports__id__in=models.Subquery(future_reports.values("id")),
                )
            )
            for transaction_to_delete in transactions_to_delete:
                transaction_to_delete.delete()


def update_election_cycle_aggregates_on_transaction_save_if_needed(
    transaction: Transaction, **kwargs
):
    schedule = transaction.get_schedule_name()
    if schedule in [Schedule.A, Schedule.B, "A", "B"]:
        # Avoid recursion when service adjusts fields via save(update_fields=...)
        update_fields = kwargs.get("update_fields")
        is_internal_update = update_fields is not None
        skip_aggregation = getattr(transaction, "_skip_aggregation", False)
        if not is_internal_update and not skip_aggregation:
            passed_old_snapshot = getattr(transaction, "_passed_old_snapshot", None)
            old_snapshot = transaction.get_old_snapshot(
                schedule, is_internal_update, passed_old_snapshot
            )
            if ENABLE_FORM_3:
                update_election_cycle_aggregates_for_transaction(
                    transaction, old_snapshot
                )
