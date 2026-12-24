from django.test import TestCase
from ..models import Form6
import datetime


class F6TestCase(TestCase):
    fixtures = ["C01234567_user_and_committee"]

    def setUp(self):
        self.valid_form_6 = Form6(
            name="test_name_1",
            original_amendment_date="2023-11-01",
        )

    def test_save_and_delete(self):
        self.valid_form_6.save()
        form_6_from_db = Form6.objects.get(name="test_name_1")
        self.assertIsInstance(form_6_from_db, Form6)
        self.assertEqual(
            form_6_from_db.original_amendment_date, datetime.date(2023, 11, 1)
        )
        form_6_from_db.delete()
        self.assertRaises(Form6.DoesNotExist, Form6.objects.get, name="test_name_1")
