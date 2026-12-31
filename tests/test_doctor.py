import unittest
from unittest.mock import patch

from scripts import doctor


class DoctorTest(unittest.TestCase):
    def test_temporary_database_is_closed_before_cleanup(self):
        with patch.object(doctor.shutil, 'which', return_value='git'):
            self.assertEqual(doctor.main(), 0)
