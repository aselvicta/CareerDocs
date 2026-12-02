from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from rest_framework.authtoken.models import Token

from accounts.models import User
from .services import ai_edit
from .services.deepseek import AIUnavailable

CV = {
    'full_name': 'Jane', 'summary': 'Analyst who builds reports.', 'headline': 'Analyst', 'template': 'classic',
    'design': {'font': 'serif'}, 'photo': 'data:image/png;base64,xxx', 'id': 7,
    'experience_structured': [{'role': 'Intern', 'company': 'Pesaflow', 'bullets': 'Built reports\nCut errors by 30%'}],
    'skills_structured': [{'category': 'Tools', 'items': 'Excel, SQL'}],
}


def run(answer, doc=CV, kind='cv', instruction='make it better'):
    with patch('documents.services.ai_edit.call_deepseek_json', return_value=answer):
        return ai_edit.edit(kind, doc, instruction)


class CleanTests(SimpleTestCase):
    def test_only_whitelisted_fields_pass(self):
        r = run({'changes': {'summary': 'Data analyst.', 'photo': 'x', 'id': 1, 'user': 3, 'title': 'y'}, 'summary': 'Shorter.'})
        self.assertEqual(r['changes'], {'summary': 'Data analyst.'})
        self.assertEqual(r['changed'], ['Profile'])

    def test_list_entries_are_reshaped(self):
        r = run({'changes': {'experience_structured': [
            {'role': 'Intern', 'company': 'Pesaflow', 'bullets': ['- Built finance reports', 'Cut errors by 30%'], 'evil': 1}]}})
        exp = r['changes']['experience_structured'][0]
        self.assertNotIn('evil', exp)
        self.assertEqual(exp['bullets'], 'Built finance reports\nCut errors by 30%')
        self.assertIs(exp['current'], False)

    def test_new_numbers_flagged_unless_user_gave_them(self):
        r = run({'changes': {'summary': 'Cut errors by 45% and saved 30% time.'}})
        self.assertEqual(r['new_numbers'], ['45'])
        r = run({'changes': {'summary': 'Saved 45% time.'}}, instruction='mention I saved 45% time')
        self.assertEqual(r['new_numbers'], [])

    def test_design_merges_and_validates(self):
        r = run({'changes': {'accent': '#1D4ED8', 'template': 'nope', 'section_order': ['skills', 'bogus']}})
        self.assertNotIn('template', r['changes'])
        d = r['changes']['design']
        self.assertEqual(d['font'], 'serif')
        self.assertEqual(d['accent'], '#1d4ed8')
        self.assertEqual(d['section_order'][0], 'skills')
        self.assertNotIn('bogus', d['section_order'])

    def test_unchanged_values_dropped_and_note_given(self):
        r = run({'changes': {'summary': CV['summary']}})
        self.assertEqual(r['changes'], {})
        self.assertTrue(r['note'])

    def test_letter_fields(self):
        r = run({'changes': {'body': 'Dear **team**', 'sender_email': 'x@y.z'}}, doc={'body': 'Old'}, kind='letter')
        self.assertEqual(r['changes'], {'body': 'Dear team'})

    def test_empty_instruction(self):
        with self.assertRaises(ai_edit.EditError):
            ai_edit.edit('cv', CV, ' ')


class EditApiTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(username='a', email='a@example.com', password='pw-123456!')
        self.client.defaults['HTTP_AUTHORIZATION'] = f'Token {Token.objects.create(user=user).key}'

    def post(self, body):
        return self.client.post('/api/ai/edit/', body, content_type='application/json')

    @patch('documents.services.ai_edit.call_deepseek_json', return_value={'changes': {'headline': 'Data Analyst'}})
    def test_ok(self, _):
        r = self.post({'kind': 'cv', 'doc': CV, 'instruction': 'Change my headline to Data Analyst'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['changes'], {'headline': 'Data Analyst'})

    def test_bad_request(self):
        self.assertEqual(self.post({'kind': 'cv', 'doc': CV, 'instruction': ''}).status_code, 400)

    @patch('documents.services.ai_edit.call_deepseek_json', side_effect=AIUnavailable('down'))
    def test_ai_down(self, _):
        self.assertEqual(self.post({'kind': 'cv', 'doc': CV, 'instruction': 'shorter'}).status_code, 503)

    def test_needs_login(self):
        self.client.defaults.pop('HTTP_AUTHORIZATION')
        self.assertIn(self.post({'doc': CV, 'instruction': 'shorter'}).status_code, (401, 403))
