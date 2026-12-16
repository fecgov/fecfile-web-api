from fecfiler.devops.management.commands.fecfile_base import FECCommand
from ...utils.report import reset_reports_on_committees_with_deleted_transactions
import structlog

logger = structlog.get_logger(__name__)


class Command(FECCommand):
    """
    Reset summary calculation status for reports on committees with deleted transactions.
    Will not start the calculation but will mark them as needing recalculation.

    This was needed as a follow-up to https://github.com/fecgov/fecfile-web-api/pull/2439
    so that any reports that might have been affected are marked for recalculation.
    """

    help = (
        "Reset summary calculation status for all reports where the committee has deleted"
        " transactions."
    )
    command_name = "reset_summary_calculations_for_deleted_transactions"

    def command(self, *args, **options):
        logger.info("""
                Beginning reset of the summary calculation status for reports on
                committees with deleted transactions
                """)
        reset_reports_on_committees_with_deleted_transactions()
        logger.info("""
                Successfully reset the summary calculation status for reports on
                committees with deleted transactions
                """)
