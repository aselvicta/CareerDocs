import copy
import io
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from docx import Document
from docx.shared import Pt, RGBColor
from rest_framework.authtoken.models import Token

from accounts.models import User
from .models import CV, CVSourceFile, Application
from .services import docx_format

SUMMARY = 'Statistics graduate who builds clear reports for finance teams and enjoys cleaning messy data.'
B1 = 'Built Excel reports for the finance team'
B2 = 'Cleaned data with SQL, cutting errors by 30%'
B3 = 'Answered customer questions at the till'


def make_docx():
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = 'Jane Wanjiru'
    doc.add_paragraph('jane@example.com | +254 700 000 000 | Nairobi')
    doc.add_heading('Profile', level=2)
    p = doc.add_paragraph()
    r = p.add_run(SUMMARY)
    r.font.size = Pt(10.5)
    r.font.color.rgb = RGBColor(0x33, 0x33, 0x66)
    doc.add_heading('Experience', level=2)
    t = doc.add_table(rows=1, cols=2)
    t.cell(0, 0).paragraphs[0].add_run('Data Intern, Pesaflow').bold = True
    t.cell(0, 1).paragraphs[0].text = 'Jun 2024 - Dec 2024'
    doc.add_paragraph(B1, style='List Bullet')
    doc.add_paragraph(B2, style='List Bullet')
    doc.add_paragraph('Cashier, Savanna Stores')
    doc.add_paragraph('• ' + B3)
    doc.add_heading('Skills', level=2)
    sp = doc.add_paragraph()
    sp.add_run('Tools: ').bold = True
    sp.add_run('Excel, SQL, Python')
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


SNAP = {
    'full_name': 'Jane Wanjiru', 'headline': '', 'email': 'jane@example.com', 'phone': '+254 700 000 000',
    'location': 'Nairobi', 'summary': SUMMARY,
    'experience_structured': [
        {'role': 'Data Intern', 'company': 'Pesaflow', 'bullets': f'{B1}\n{B2}'},
        {'role': 'Cashier', 'company': 'Savanna Stores', 'bullets': B3},
    ],
    'education_structured': [],
    'skills_structured': [{'category': 'Tools', 'items': 'Excel, SQL, Python'}],
    'projects': [],
}


def texts(data):
    doc = Document(io.BytesIO(data))
    body = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                body += [p.text for p in c.paragraphs]
    return doc, body


class RenderTests(SimpleTestCase):
    def setUp(self):
        self.src = make_docx()
        self.cv = copy.deepcopy(SNAP)

    def test_no_changes_means_nothing_reported(self):
        _, report = docx_format.render(self.src, SNAP, self.cv)
        self.assertEqual(report, {'applied': [], 'skipped': []})

    def test_summary_replaced_and_formatting_kept(self):
        self.cv['summary'] = 'Junior data analyst with SQL and Excel reporting experience for finance teams.'
        data, report = docx_format.render(self.src, SNAP, self.cv)
        self.assertIn('Profile summary', report['applied'])
        doc, body = texts(data)
        self.assertIn(self.cv['summary'], body)
        self.assertNotIn(SUMMARY, body)
        para = next(p for p in doc.paragraphs if p.text == self.cv['summary'])
        self.assertEqual(para.runs[0].font.size, Pt(10.5))
        self.assertEqual(para.runs[0].font.color.rgb, RGBColor(0x33, 0x33, 0x66))

    def test_bullets_rewritten_added_and_style_kept(self):
        new = ['Cleaned finance data with SQL, cutting errors by 30%', 'Built Excel reports for finance',
               'Documented the reporting process for new interns']
        self.cv['experience_structured'][0]['bullets'] = '\n'.join(new)
        data, report = docx_format.render(self.src, SNAP, self.cv)
        self.assertIn('Data Intern at Pesaflow', report['applied'])
        doc, body = texts(data)
        bullets = [p for p in doc.paragraphs if p.style.name == 'List Bullet']
        self.assertEqual([p.text for p in bullets], new)

    def test_fewer_bullets_removes_extras(self):
        self.cv['experience_structured'][0]['bullets'] = 'Cleaned finance data with SQL'
        data, _ = docx_format.render(self.src, SNAP, self.cv)
        doc, _ = texts(data)
        self.assertEqual([p.text for p in doc.paragraphs if p.style.name == 'List Bullet'], ['Cleaned finance data with SQL'])

    def test_typed_bullet_symbol_is_kept(self):
        self.cv['experience_structured'][1]['bullets'] = 'Handled customer queries and cash at the till'
        data, _ = docx_format.render(self.src, SNAP, self.cv)
        _, body = texts(data)
        self.assertIn('• Handled customer queries and cash at the till', body)

    def test_skills_keep_bold_category(self):
        self.cv['skills_structured'] = [{'category': 'Data', 'items': 'SQL, Excel, Python'}]
        data, report = docx_format.render(self.src, SNAP, self.cv)
        self.assertIn('Skills', report['applied'])
        doc, body = texts(data)
        self.assertIn('Data: SQL, Excel, Python', body)
        para = next(p for p in doc.paragraphs if p.text.startswith('Data:'))
        self.assertTrue(para.runs[0].bold)

    def test_name_in_header_and_email_inline(self):
        self.cv['full_name'] = 'Jane W. Otieno'
        self.cv['email'] = 'jane.o@example.com'
        data, report = docx_format.render(self.src, SNAP, self.cv)
        doc = Document(io.BytesIO(data))
        self.assertEqual(doc.sections[0].header.paragraphs[0].text, 'Jane W. Otieno')
        self.assertIn('jane.o@example.com | +254 700 000 000 | Nairobi', [p.text for p in doc.paragraphs])

    def test_added_role_and_section_order_are_reported_not_guessed(self):
        self.cv['experience_structured'].append({'role': 'Volunteer', 'company': 'Red Cross', 'bullets': 'Helped'})
        _, report = docx_format.render(self.src, SNAP, self.cv, section_order_changed=True)
        labels = [s['label'] for s in report['skipped']]
        self.assertIn('Volunteer at Red Cross', labels)
        self.assertIn('Section order', labels)


class KeepFormatApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='a', email='a@example.com', password='pw-123456!')
        self.client.defaults['HTTP_AUTHORIZATION'] = f'Token {Token.objects.create(user=self.user).key}'

    def _import(self, keep):
        parsed = {**SNAP, 'education': '', 'experience': '', 'certifications': [], 'languages': [], 'awards': [],
                  'references': [], 'links': []}
        with patch('documents.services.cv_import.parse_with_ai', return_value=parsed):
            f = SimpleUploadedFile('Jane CV.docx', make_docx())
            return self.client.post('/api/cvs/import/', {'file': f, 'keep_format': '1' if keep else ''})

    def test_import_without_keep_stores_nothing(self):
        r = self._import(False)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['cv']['source_name'], '')
        self.assertFalse(CVSourceFile.objects.exists())

    def test_keep_edit_export_and_copy(self):
        cv_id = self._import(True).json()['cv']['id']
        self.assertEqual(CV.objects.get(pk=cv_id).source_name, 'Jane CV.docx')
        self.client.patch(f'/api/cvs/{cv_id}/', {'summary': 'Junior data analyst for finance teams.'},
                          content_type='application/json')
        report = self.client.get(f'/api/cvs/{cv_id}/export/original/?check=1').json()
        self.assertIn('Profile summary', report['applied'])
        r = self.client.get(f'/api/cvs/{cv_id}/export/original/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Junior data analyst for finance teams.', texts(r.content)[1])
        # A tailored copy gets its own copy of the file; deleting the original keeps it working.
        new = self.client.post('/api/cvs/', {'title': 'Tailored', 'summary': 'x', 'source_from': cv_id},
                               content_type='application/json').json()
        self.assertEqual(new['source_name'], 'Jane CV.docx')
        self.client.delete(f'/api/cvs/{cv_id}/')
        self.assertEqual(self.client.get(f"/api/cvs/{new['id']}/export/original/").status_code, 200)

    def test_cannot_copy_another_users_file(self):
        cv_id = self._import(True).json()['cv']['id']
        other = User.objects.create_user(username='b', email='b@example.com', password='pw-123456!')
        self.client.defaults['HTTP_AUTHORIZATION'] = f'Token {Token.objects.create(user=other).key}'
        new = self.client.post('/api/cvs/', {'title': 'x', 'source_from': cv_id}, content_type='application/json').json()
        self.assertEqual(new['source_name'], '')
        self.assertEqual(self.client.get(f'/api/cvs/{cv_id}/export/original/').status_code, 404)

    def test_no_file_is_404(self):
        cv = CV.objects.create(user=self.user, summary='x')
        self.assertEqual(self.client.get(f'/api/cvs/{cv.pk}/export/original/').status_code, 404)


class LetterFromJobTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='a', email='a@example.com', password='pw-123456!')
        self.client.defaults['HTTP_AUTHORIZATION'] = f'Token {Token.objects.create(user=self.user).key}'

    def test_application_keeps_advert_but_list_omits_it(self):
        app = self.client.post('/api/applications/', {'job_title': 'Analyst', 'job_description': 'Long advert'},
                               content_type='application/json').json()
        self.assertEqual(self.client.get(f"/api/applications/{app['id']}/").json()['job_description'], 'Long advert')
        self.assertNotIn('job_description', self.client.get('/api/applications/').json()[0])

    @patch('documents.api_views.deepseek_cover_letter_from_cv', return_value='Dear body')
    def test_letter_uses_the_whole_cv(self, gen):
        cv = CV.objects.create(user=self.user, summary='Grad', experience_structured=[{'role': 'Intern', 'bullets': 'SQL'}])
        r = self.client.post('/api/ai/tailor-letter/', {'cv_id': cv.pk, 'job_description': 'Advert', 'company': 'Kilele',
                                                         'job_title': 'Analyst'}, content_type='application/json')
        self.assertEqual(r.json()['body'], 'Dear body')
        cv_arg = gen.call_args[0][0]
        self.assertEqual(cv_arg['experience_structured'][0]['role'], 'Intern')
        self.assertEqual(gen.call_args[0][3], 'Analyst')
