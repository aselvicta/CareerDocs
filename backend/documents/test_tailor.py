import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from rest_framework.authtoken.models import Token

from accounts.models import User
from .models import CV
from .services import job_advert, tailor

CV_DATA = {
    'headline': 'Graduate',
    'summary': 'Statistics graduate who builds reports.',
    'experience_structured': [
        {'role': 'Data Intern', 'company': 'Pesaflow', 'start_date': 'Jun 2024', 'end_date': 'Dec 2024',
         'current': False, 'bullets': 'Built Excel reports for finance\nCleaned data with SQL, cutting errors by 30%'},
        {'role': 'Cashier', 'company': 'Savanna Stores', 'start_date': '2022', 'end_date': '2023',
         'current': False, 'bullets': 'Served customers\nBalanced the till'},
    ],
    'skills_structured': [{'category': 'Tools', 'items': 'Excel, SQL, Python'}],
    'education_structured': [{'degree': 'BSc Statistics', 'institution': 'University of Nairobi'}],
    'projects': [{'name': 'Sales dashboard', 'description': 'A dashboard of shop sales.', 'tech': 'Python'}],
}

JOB = {'job_title': 'Junior Data Analyst', 'company': 'Kilele', 'keywords': ['SQL', 'Power BI', 'Excel']}

AI_ANSWER = {
    'headline': 'Junior Data Analyst',
    'summary': 'Statistics graduate with SQL and Excel reporting experience.',
    'experience': [
        {'i': 0, 'bullets': ['Cleaned finance data with SQL, cutting errors by 30%',
                             'Built Excel reports used by 12 finance staff']},
        {'i': 1, 'bullets': ['Served customers']},
        {'i': 7, 'bullets': ['Invented role']},
    ],
    'projects': [{'i': 0, 'description': 'Built a Python dashboard tracking shop sales.'}],
    'skills': [{'category': 'Data', 'items': ['SQL', 'Excel', 'Power BI', 'Python']}],
    'section_order': ['summary', 'skills', 'experience', 'projects', 'education', 'awards'],
    'notes': {'summary': 'Leads with the role.', 'experience': {'0': 'SQL first.'}},
    'gaps': [{'requirement': 'Power BI', 'advice': 'Add it if you have used it.'}],
}


class BuildChangesTests(SimpleTestCase):
    def setUp(self):
        self.result = tailor.build_changes(CV_DATA, AI_ANSWER)
        self.by_id = {c['id']: c for c in self.result['changes']}

    def test_one_change_per_touched_part(self):
        self.assertEqual(set(self.by_id), {'headline', 'summary', 'exp:0', 'exp:1', 'proj:0', 'skills', 'order'})

    def test_unknown_experience_index_is_ignored(self):
        self.assertNotIn('exp:7', self.by_id)

    def test_invented_number_is_flagged_but_original_one_is_not(self):
        warnings = ' '.join(self.by_id['exp:0']['warnings'])
        self.assertIn('12', warnings)
        self.assertNotIn('30', warnings)

    def test_skill_not_in_cv_is_unverified(self):
        self.assertEqual(self.by_id['skills']['unverified'], ['Power BI'])

    def test_section_order_keeps_only_sections_the_cv_has(self):
        self.assertEqual(self.by_id['order']['after'], ['summary', 'skills', 'experience', 'projects', 'education'])

    def test_notes_and_gaps_pass_through(self):
        self.assertEqual(self.by_id['exp:0']['reason'], 'SQL first.')
        self.assertEqual(self.result['gaps'][0]['requirement'], 'Power BI')

    def test_unchanged_text_is_not_a_change(self):
        out = tailor.build_changes(CV_DATA, {'headline': 'Graduate', 'summary': CV_DATA['summary']})
        self.assertEqual(out['changes'], [])


class AdvertParsingTests(SimpleTestCase):
    def test_jobposting_json_ld(self):
        ld = json.dumps({'@context': 'https://schema.org', '@graph': [{
            '@type': 'JobPosting', 'title': 'Junior Data Analyst',
            'hiringOrganization': {'@type': 'Organization', 'name': 'Kilele Telecom'},
            'jobLocation': {'address': {'addressLocality': 'Nairobi', 'addressCountry': 'KE'}},
            'description': '<p>You will build <b>Power BI</b> dashboards.</p><ul><li>SQL</li><li>Excel</li></ul>'
                           '<p>We value curiosity and clear communication with finance teams.</p>',
        }]})
        text = job_advert.jobposting_text([ld])
        self.assertIn('Job title: Junior Data Analyst', text)
        self.assertIn('Company: Kilele Telecom', text)
        self.assertIn('Nairobi, KE', text)
        self.assertIn('- SQL', text)
        self.assertNotIn('<b>', text)

    def test_html_to_text_skips_scripts_and_menus(self):
        text = job_advert.html_to_text('<nav>Home Jobs</nav><script>x=1</script><p>Real advert</p>')
        self.assertEqual(text, 'Real advert')

    def test_private_addresses_are_refused(self):
        for url in ('http://127.0.0.1/', 'http://169.254.169.254/latest', 'http://10.0.0.5/', 'ftp://example.com/'):
            with self.assertRaises(job_advert.AdvertError):
                job_advert._check_host(url)

    def test_image_files_are_rejected_server_side(self):
        with self.assertRaises(job_advert.AdvertError):
            job_advert.read_file(SimpleUploadedFile('advert.png', b'\x89PNG....'))

    def test_text_file(self):
        body = ('Junior Data Analyst at Kilele. You will build dashboards in Power BI and write SQL. '
                'Requirements: degree in statistics, Excel, two years of experience.').encode()
        self.assertIn('Power BI', job_advert.read_file(SimpleUploadedFile('advert.txt', body)))


ADVERT = ('Junior Data Analyst, Kilele Telecom, Nairobi. You will build Power BI dashboards, write SQL '
          'and support the finance team. Must have: SQL, Excel, a degree in a numerate subject.')


class TailorApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='a', email='a@example.com', password='pw-123456!')
        self.client.defaults['HTTP_AUTHORIZATION'] = f'Token {Token.objects.create(user=self.user).key}'
        self.cv = CV.objects.create(user=self.user, full_name='Jane', **CV_DATA)

    @patch('documents.services.job_advert.call_deepseek_json', return_value={**JOB, 'must_have': ['SQL']})
    def test_advert_from_text(self, _ai):
        r = self.client.post('/api/tailor/advert/', {'text': ADVERT}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['job']['job_title'], 'Junior Data Analyst')

    def test_advert_too_short(self):
        r = self.client.post('/api/tailor/advert/', {'text': 'Analyst'}, content_type='application/json')
        self.assertEqual(r.status_code, 400)

    @patch('documents.services.tailor.call_deepseek_json', return_value=AI_ANSWER)
    def test_run_returns_changes_and_saves_nothing(self, _ai):
        r = self.client.post('/api/tailor/run/', {'cv_id': self.cv.pk, 'job_text': ADVERT, 'job': JOB},
                             content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(any(c['id'] == 'summary' for c in r.json()['changes']))
        self.cv.refresh_from_db()
        self.assertEqual(self.cv.summary, CV_DATA['summary'])
        self.assertEqual(CV.objects.count(), 1)

    def test_run_refuses_someone_elses_cv(self):
        other = User.objects.create_user(username='b', email='b@example.com', password='pw-123456!')
        cv = CV.objects.create(user=other, summary='x')
        r = self.client.post('/api/tailor/run/', {'cv_id': cv.pk, 'job_text': ADVERT, 'job': JOB},
                             content_type='application/json')
        self.assertEqual(r.status_code, 400)

    def test_run_without_ai_key_is_503(self):
        with self.settings(DOCS_GENERATOR_API_KEY=''):
            r = self.client.post('/api/tailor/run/', {'cv_id': self.cv.pk, 'job_text': ADVERT, 'job': JOB},
                                 content_type='application/json')
        self.assertEqual(r.status_code, 503)
