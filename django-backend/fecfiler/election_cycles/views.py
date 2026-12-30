from .models import ElectionCycle
from .serializers import ElectionCycleSerializer
from fecfiler.committee_accounts.views import CommitteeOwnedViewMixin
from fecfiler.transactions.aggregation import (
    process_aggregation_for_entity_election_cycle,
)
from rest_framework.viewsets import ModelViewSet
from rest_framework.pagination import PageNumberPagination
from rest_framework.filters import OrderingFilter
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from fecfiler.reports.form_3.models import Form3
from django.db.models import Exists, OuterRef, Q
from django.utils.dateparse import parse_date
from fecfiler.reports.models import Report
from fecfiler.reports.report_code_label import report_code_label_mapping
from django.db.transaction import atomic
from rest_framework.exceptions import ValidationError
from rest_framework.status import HTTP_200_OK
from datetime import timedelta, datetime


class ElectionCyclesListPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class ElectionCyclesViewSet(CommitteeOwnedViewMixin, ModelViewSet):
    def get_queryset(self):
        cycles = (
            super()
            .get_queryset()
            .annotate(
                has_form3=Exists(
                    Form3.objects.filter(
                        Q(election_cycle_id=OuterRef("pk"))
                        | Q(next_election_cycle_id=OuterRef("pk"))
                    )
                )
            )
        )
        return cycles

    """
    This viewset automatically provides `list`, `create`, `retrieve`,
    `update` and `destroy` actions.
    """
    queryset = ElectionCycle.objects.all()

    serializer_class = ElectionCycleSerializer
    pagination_class = ElectionCyclesListPagination

    filter_backends = [OrderingFilter]
    ordering = ["-election_year", "-start_date"]
    ordering_fields = [
        "election_year",
        "start_date",
        "office",
        "election_type",
    ]

    @action(detail=False, methods=["post"], url_path="multi-save")
    def multi_save(self, request):
        proposed_cycles = request.data

        if not isinstance(proposed_cycles, list) or not proposed_cycles:
            raise ValidationError({"cycles": "At least one election cycle is required."})

        with atomic():
            existing_by_id, existing_ids = self._get_existing_cycles(proposed_cycles)
            reports = list(
                Report.objects.filter(
                    Q(form_3__election_cycle_id__in=existing_ids)
                    | Q(form_3__next_election_cycle_id__in=existing_ids)
                )
                .select_related("form_3")
                .distinct()
            )

            saved_cycles = self._save_cycles(proposed_cycles, existing_by_id)
            self._update_form3_election_cycles(reports)
            self._update_aggregates_for_cycles(saved_cycles)

        return Response(
            self.get_serializer(saved_cycles, many=True).data,
            status=HTTP_200_OK,
        )

    def create(self, request):
        with atomic():
            response = super(ModelViewSet, self).create(request)
            start_date = datetime.fromisoformat(response.data.get("start_date"))
            end_date = datetime.fromisoformat(response.data.get("end_date"))
            self._update_election_cycle_aggregates(start_date, end_date)
        return response

    def update(self, request, pk=None):
        with atomic():
            instance = self.get_object()
            response = super(ModelViewSet, self).update(request, pk)
            instance.refresh_from_db()
            self._update_election_cycle_aggregates(instance.start_date, instance.end_date)
        return response

    @action(detail=False, methods=["get"], url_path="check-overlap")
    def check_overlap(self, request):
        """
        Checks if a given date range overlaps with any existing election cycles
        for the current committee account, returning which bound(s) fail.

        Expected query params:
        - start_date (YYYY-MM-DD)
        - end_date (YYYY-MM-DD)
        - exclude_ids (optional list of ids)
        """
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")
        exclude_ids = request.query_params.get("exclude_ids")

        if not start_date or not end_date:
            return Response(
                {"error": "Both start_date and end_date query parameters are required."},
                status=HTTP_400_BAD_REQUEST,
            )

        queryset = self.get_queryset()
        if exclude_ids:
            queryset = queryset.exclude(id__in=exclude_ids.split(","))

        overlapping_records = queryset.filter(
            start_date__lte=end_date, end_date__gte=start_date
        )

        is_overlapping = overlapping_records.exists()

        start_date_failed = False
        end_date_failed = False

        if is_overlapping:
            start_date_failed = overlapping_records.filter(
                start_date__lte=start_date, end_date__gte=start_date
            ).exists()

            end_date_failed = overlapping_records.filter(
                start_date__lte=end_date, end_date__gte=end_date
            ).exists()

            if not start_date_failed and not end_date_failed:
                start_date_failed = True
                end_date_failed = True

        return Response(
            {
                "start_date": start_date_failed,
                "end_date": end_date_failed,
            }
        )

    @action(detail=False, methods=["get"], url_path="find-by-coverage")
    def find_by_coverage(self, request):
        start_date = parse_date(request.query_params.get("start_date", ""))
        end_date = parse_date(request.query_params.get("end_date", ""))

        if start_date is None or end_date is None:
            return Response(
                {
                    "error": (
                        "Both start_date and end_date query parameters "
                        "are required and must be valid dates."
                    )
                },
                status=HTTP_400_BAD_REQUEST,
            )

        if start_date > end_date:
            return Response(
                {"error": "start_date must be less than or equal to end_date."},
                status=HTTP_400_BAD_REQUEST,
            )

        queryset = self.get_queryset()

        election_cycle = queryset.filter(
            start_date__lte=start_date,
            end_date__gte=start_date,
        ).first()

        if not election_cycle:
            return Response({"needs_cycle": True, "needs_next_cycle": False})

        response_data = {
            "needs_cycle": False,
            "needs_next_cycle": False,
            "election_cycle": self.get_serializer(election_cycle).data,
        }

        if end_date <= election_cycle.end_date:
            return Response(response_data)

        next_cycle = (
            queryset.filter(start_date__gt=election_cycle.end_date)
            .order_by("start_date")
            .first()
        )

        response_data["needs_next_cycle"] = (
            not next_cycle
            or next_cycle.start_date != election_cycle.end_date + timedelta(days=1)
            or end_date < next_cycle.start_date
            or end_date > next_cycle.end_date
        )
        if response_data["needs_next_cycle"]:
            return Response(response_data)

        response_data["next_election_cycle"] = self.get_serializer(next_cycle).data
        return Response(response_data)

    @action(detail=False, methods=["post"], url_path="validate-report-coverage")
    def validate_report_coverage(self, request):
        proposed_cycles = request.data.get("cycles", [])
        existing_cycles = [
            cycle for cycle in proposed_cycles if not cycle["id"].startswith("temp")
        ]
        new_cycles = [
            cycle for cycle in proposed_cycles if cycle["id"].startswith("temp")
        ]
        edited_ids = [cycle["id"] for cycle in existing_cycles]
        queryset = self.get_queryset()

        election_cycles = list(queryset.values("id", "start_date", "end_date"))

        # replace the start and end dates of the edited cycles with the proposed dates
        proposed_by_id = {cycle["id"]: cycle for cycle in existing_cycles}

        for cycle in election_cycles:
            proposed = proposed_by_id.get(str(cycle["id"]))
            if proposed:
                cycle["start_date"] = parse_date(proposed["start_date"])
                cycle["end_date"] = parse_date(proposed["end_date"])

        # Include new cycles in the effective coverage ranges.
        election_cycles.extend(
            {
                "id": cycle["id"],
                "start_date": parse_date(cycle["start_date"]),
                "end_date": parse_date(cycle["end_date"]),
            }
            for cycle in new_cycles
        )

        # Find reports associated with any of the edited cycles.
        reports = Report.objects.filter(
            Q(form_3__election_cycle_id__in=edited_ids)
            | Q(form_3__next_election_cycle_id__in=edited_ids)
        ).select_related("form_3")

        invalid_reports = []
        for report in reports:
            if not is_coverage_valid(
                report.coverage_from_date,
                report.coverage_through_date,
                election_cycles,
            ):
                invalid_reports.append(
                    {
                        "report_code": report.report_code,
                        "report_code_label": report_code_label_mapping.get(
                            report.report_code,
                            report.report_code,
                        ),
                        "coverage_from_date": report.coverage_from_date,
                        "coverage_through_date": report.coverage_through_date,
                    }
                )
        invalid_reports.sort(
            key=lambda report: report["coverage_from_date"],
            reverse=True,
        )

        return Response(
            {
                "valid": not invalid_reports,
                "invalid_reports": invalid_reports,
            }
        )

    def _get_existing_cycles(self, proposed_cycles):
        existing_cycles = [
            cycle
            for cycle in proposed_cycles
            if not str(cycle.get("id", "")).startswith("temp")
        ]

        existing_ids = [cycle.get("id") for cycle in existing_cycles]

        if None in existing_ids or len(existing_ids) != len(set(existing_ids)):
            raise ValidationError({"cycles": "Invalid or duplicate election cycle IDs."})

        existing_by_id = {
            str(cycle.id): cycle
            for cycle in self.get_queryset()
            .select_for_update()
            .filter(id__in=existing_ids)
        }

        if len(existing_by_id) != len(existing_ids):
            raise ValidationError(
                {"cycles": "One or more election cycles could not be found."}
            )

        return existing_by_id, existing_ids

    def _save_cycles(self, proposed_cycles, existing_by_id):
        saved_cycles = []

        for cycle_data in proposed_cycles:
            cycle_data = cycle_data.copy()
            cycle_id = str(cycle_data.pop("id", ""))

            if cycle_id.startswith("temp"):
                serializer = self.get_serializer(data=cycle_data)
                serializer.is_valid(raise_exception=True)
                self.perform_create(serializer)
            else:
                serializer = self.get_serializer(
                    existing_by_id[cycle_id],
                    data=cycle_data,
                )
                serializer.is_valid(raise_exception=True)
                self.perform_update(serializer)

            saved_cycles.append(serializer.instance)

        return saved_cycles

    def _update_form3_election_cycles(self, reports):
        election_cycles = list(self.get_queryset().order_by("start_date"))
        form3s_to_update = []
        reports_to_update = []

        for report in reports:
            if report.coverage_from_date is None or report.coverage_through_date is None:
                raise ValidationError(
                    f"Report {report.report_code} has incomplete coverage dates."
                )

            election_cycle, next_election_cycle = get_election_cycles_for_coverage(
                report.coverage_from_date,
                report.coverage_through_date,
                election_cycles,
            )

            if election_cycle is None:
                raise ValidationError(
                    f"Report {report.report_code} is no longer "
                    "covered by election cycles."
                )

            report.form_3.election_cycle = election_cycle
            report.form_3.next_election_cycle = next_election_cycle
            form3s_to_update.append(report.form_3)
            reports_to_update.append(report)

        if form3s_to_update:
            Form3.objects.bulk_update(
                form3s_to_update,
                ["election_cycle", "next_election_cycle"],
            )
            Report.mark_calculations_dirty(reports_to_update)

    def _update_aggregates_for_cycles(self, saved_cycles):
        processed_ranges = set()

        for cycle in saved_cycles:
            date_range = (cycle.start_date, cycle.end_date)

            if date_range not in processed_ranges:
                self._update_election_cycle_aggregates(*date_range)
                processed_ranges.add(date_range)

    def _update_election_cycle_aggregates(self, start_date, end_date):
        committee_uuid = self.get_committee_uuid()
        process_aggregation_for_entity_election_cycle(
            committee_uuid,
            start_date,
            end_date,
        )


def is_coverage_valid(report_start, report_end, election_cycles):
    cycles = sorted(
        (
            cycle["start_date"],
            cycle["end_date"],
        )
        for cycle in election_cycles
        if cycle["start_date"] <= report_end and cycle["end_date"] >= report_start
    )

    if not cycles or len(cycles) > 2:
        return False

    covered_through = report_start - timedelta(days=1)

    for start_date, end_date in cycles:
        if start_date > covered_through + timedelta(days=1):
            return False

        covered_through = max(covered_through, end_date)

        if covered_through >= report_end:
            return True

    return False


def get_election_cycles_for_coverage(start_date, end_date, election_cycles):
    election_cycle = next(
        (
            cycle
            for cycle in election_cycles
            if cycle.start_date <= start_date <= cycle.end_date
        ),
        None,
    )

    if election_cycle is None:
        return None, None

    if end_date <= election_cycle.end_date:
        return election_cycle, None

    next_election_cycle = next(
        (
            cycle
            for cycle in election_cycles
            if cycle.start_date == election_cycle.end_date + timedelta(days=1)
            and cycle.end_date >= end_date
        ),
        None,
    )

    if next_election_cycle is None:
        return None, None

    return election_cycle, next_election_cycle
