from django.test import SimpleTestCase
from django.core.exceptions import ValidationError
from .slip_reference import validate_slip_reference

class RRNReferenceTests(SimpleTestCase):
    def test_rrn_and_existing_card_reference_are_accepted(self):
        for value in ['727472150534','631313012611','000472150534','7Z748C145928']:
            self.assertEqual(validate_slip_reference(value,'pos'),value)
        self.assertEqual(validate_slip_reference('7274 7215 0534','pos'),'727472150534')
    def test_letters_are_normalized_to_uppercase(self):
        self.assertEqual(validate_slip_reference('7z748c145928','pos'),'7Z748C145928')

    def test_stan_auth_code_and_wrong_lengths_are_rejected(self):
        for value in ['150538','0','72747215053','7274721505340','72747215053-']:
            with self.assertRaises(ValidationError):validate_slip_reference(value,'pos')
