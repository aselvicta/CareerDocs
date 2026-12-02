"""
REST API for React frontend. Token auth (Header: Authorization: Token <key>).
"""
import json
import re

from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.decorators import parser_classes
from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_exempt
from django.conf import settings
from django.http import JsonResponse
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.authtoken.models import Token
from accounts.models import User, Profile
from .models import CV, Letter, CVRevision, LetterRevision, Application, GmailAccount, CVSourceFile
from .serializers import (
    CVSerializer, LetterSerializer, ApplicationSerializer, ApplicationListSerializer, CVListSerializer,
    LetterListSerializer,
)
from .services.deepseek import (
    deepseek_enhance_text,
    deepseek_suggest_alternatives,
    deepseek_generate_letter_body,
    deepseek_write_email,
    deepseek_help_answer,
    deepseek_tailor_cv,
    deepseek_tailor_cover_letter,
    deepseek_ats_analyze,
    deepseek_cover_letter_from_cv,
)
from .services.export_pdf import build_cv_pdf, build_letter_pdf
from .services.export_docx import build_cv_docx, build_letter_docx
from .services import docx_format
from .services import cv_import
from .services import job_advert, tailor as tailor_service, ai_edit
from .services.deepseek import AIUnavailable
from .catalog import TEMPLATE_IDS
from .serializers import CVPreviewSerializer


def _user_json(user):
    return {
        'id': user.pk,
        'email': user.email,
        'username': getattr(user, 'username', ''),
        'is_staff': bool(getattr(user, 'is_staff', False)),
    }


_HEAVY_CV_FIELDS = (
    'summary', 'experience', 'education', 'skills', 'experience_structured', 'education_structured',
    'skills_structured', 'certifications', 'projects', 'languages', 'awards', 'references', 'photo',
)

_SORTS = {'updated': '-updated_at', 'created': '-created_at', 'title': 'title', 'oldest': 'updated_at'}


def _search_sort(request, qs, fields):
    """Apply ?q= (case-insensitive contains over `fields`) and ?sort= (updated|created|title|oldest)."""
    q = (request.query_params.get('q') or '').strip()
    if q:
        cond = Q()
        for f in fields:
            cond |= Q(**{f'{f}__icontains': q})
        qs = qs.filter(cond)
    sort = _SORTS.get(request.query_params.get('sort') or '')
    return qs.order_by(sort) if sort else qs


def _list_response(request, qs, serializer_cls, **ser_kwargs):
    """
    List helper. Default: plain array (backwards compatible).
    ?limit=N  -> first N items (array).
    ?page=N[&page_size=M] -> {results, page, pages, total, page_size}.
    """
    params = request.query_params

    def _int(name, default, lo, hi):
        try:
            return max(lo, min(hi, int(params.get(name))))
        except (TypeError, ValueError):
            return default

    qs = qs.order_by(*(qs.query.order_by or qs.model._meta.ordering), '-pk')
    if params.get('page'):
        size = _int('page_size', 12, 1, 100)
        total = qs.count()
        pages = max(1, -(-total // size))
        page = _int('page', 1, 1, pages)
        rows = qs[(page - 1) * size: page * size]
        return Response({
            'results': serializer_cls(rows, many=True, **ser_kwargs).data,
            'page': page, 'pages': pages, 'total': total, 'page_size': size,
        })
    if params.get('limit'):
        qs = qs[:_int('limit', 10, 1, 100)]
    return Response(serializer_cls(qs, many=True, **ser_kwargs).data)


# ---------- Auth ----------
@ensure_csrf_cookie
@require_GET
def api_csrf(request):
    return JsonResponse({'ok': True})


@require_GET
def api_site_info(request):
    """Public site details the frontend shows on its legal pages. Set CONTACT_EMAIL in the environment."""
    return JsonResponse({'contact_email': settings.CONTACT_EMAIL})


@csrf_exempt
@require_POST
def api_register(request):
    try:
        data = json.loads(request.body) if request.body else {}
    except json.JSONDecodeError as e:
        return JsonResponse({'error': f'Invalid JSON: {e}'}, status=400)
    try:
        email = (data.get('email') or '').strip().lower()
        username = ((data.get('username') or '').strip() or email)
        password = (data.get('password') or data.get('password1') or '').strip()
        password2 = data.get('password2')
        if password2 not in (None, '') and password != str(password2).strip():
            return JsonResponse({'error': 'Passwords do not match'}, status=400)
        if not email:
            return JsonResponse({'error': 'Email is required'}, status=400)
        if not password:
            return JsonResponse({'error': 'Password is required'}, status=400)
        if User.objects.filter(email__iexact=email).exists():
            return JsonResponse({'error': 'Email already registered'}, status=400)
        if len(username) > 150:
            username = (email.split('@')[0] if '@' in email else email)[:150] or 'user'
        # Ensure username is unique (email may equal username across users differently)
        base_username = username
        c = 0
        while User.objects.filter(username=username).exists():
            c += 1
            username = (
                f"{base_username}_{c}"
                if c < 500
                else f"u{c}_{email.split('@')[0]}"[:140]
            )
        candidate = User(username=username, email=email)
        try:
            validate_password(password, candidate)
        except DjangoValidationError as e:
            return JsonResponse({'error': ' '.join(e.messages)}, status=400)
        user = User.objects.create_user(username=username, email=email, password=password)
        token, _ = Token.objects.get_or_create(user=user)
        login(request, user)
        return JsonResponse({'user': _user_json(user), 'token': token.key})
    except IntegrityError:
        return JsonResponse(
            {'error': 'This email or username is already taken. Try signing in.'},
            status=400,
        )
    except DjangoValidationError as e:
        return JsonResponse({'error': ' '.join(e.messages)}, status=400)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)


@csrf_exempt
@require_POST
def api_login(request):
    try:
        data = json.loads(request.body) if request.body else {}
        email_raw = (data.get('email', '') or '').strip()
        password = data.get('password', '')
        if not email_raw or not password:
            return JsonResponse({'error': 'email and password required'}, status=400)
        user = User.objects.filter(email__iexact=email_raw).first()
        if user is None or not user.check_password(password):
            return JsonResponse({'error': 'Invalid email or password'}, status=401)
        if not user.is_active:
            return JsonResponse({'error': 'This account has been disabled.'}, status=403)
        login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        token, _ = Token.objects.get_or_create(user=user)
        return JsonResponse({'user': _user_json(user), 'token': token.key})
    except json.JSONDecodeError as e:
        return JsonResponse({'error': f'Invalid JSON: {e}'}, status=400)
    except Exception as e:
        from django.conf import settings
        if settings.DEBUG:
            return JsonResponse({'error': str(e)}, status=500)
        return JsonResponse({'error': 'An error occurred'}, status=500)


@csrf_exempt
@require_POST
def api_logout(request):
    if getattr(request, 'user', None) and request.user.is_authenticated:
        Token.objects.filter(user=request.user).delete()
    logout(request)
    return JsonResponse({'ok': True})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_delete_account(request):
    """
    Permanently delete the signed-in user and everything linked to them.
    The body must repeat the account email ({"confirm": "<email>"}) so a stray request cannot do this.
    """
    from analytics.models import ActivityEvent
    from . import gmail

    user = request.user
    typed = str((request.data or {}).get('confirm') or '').strip().lower()
    if not typed or typed != (user.email or '').strip().lower():
        return Response({'error': 'Type your account email exactly to confirm.'}, status=status.HTTP_400_BAD_REQUEST)

    # Revoke Gmail access at Google first (best effort), then drop the stored tokens.
    for acct in GmailAccount.objects.filter(user=user):
        gmail.disconnect(acct)
    # Activity logs keep rows with user=NULL on delete; remove them so no IP/user agent trail remains.
    ActivityEvent.objects.filter(user=user).delete()
    logout(request)
    # Cascades to profile, CVs, letters, revisions, applications and the API token.
    user.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(['GET'])
@permission_classes([AllowAny])
def api_me(request):
    try:
        if not request.user.is_authenticated:
            return Response({'user': None}, status=status.HTTP_401_UNAUTHORIZED)
        return Response({'user': _user_json(request.user)})
    except Exception as e:
        from django.conf import settings
        if settings.DEBUG:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        raise


# ---------- Profile (default info for CVs/letters) ----------
@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def api_profile(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    if request.method == 'GET':
        return Response({
            'full_name': profile.full_name or '',
            'email': profile.email or '',
            'phone': profile.phone or '',
            'location': profile.location or '',
            'summary': profile.summary or '',
            'references': profile.references or [],
        })
    # PATCH
    for field in ('full_name', 'email', 'phone', 'location', 'summary'):
        if field in request.data:
            setattr(profile, field, request.data.get(field, '') or '')
    if 'references' in request.data:
        refs = request.data.get('references')
        profile.references = refs if isinstance(refs, list) else []
    profile.save()
    return Response({
        'full_name': profile.full_name or '',
        'email': profile.email or '',
        'phone': profile.phone or '',
        'location': profile.location or '',
        'summary': profile.summary or '',
        'references': profile.references or [],
    })


# ---------- CV ----------
def _cv_snapshot(cv):
    return {
        'title': cv.title or '',
        'template': cv.template or 'classic',
        'design': cv.design or {},
        'headline': cv.headline or '',
        'links': cv.links or [],
        'full_name': cv.full_name or '',
        'email': cv.email or '',
        'phone': cv.phone or '',
        'location': cv.location or '',
        'summary': cv.summary or '',
        'experience': cv.experience or '',
        'education': cv.education or '',
        'skills': cv.skills or '',
        'experience_structured': cv.experience_structured or [],
        'education_structured': cv.education_structured or [],
        'skills_structured': cv.skills_structured or [],
        'certifications': cv.certifications or [],
        'projects': cv.projects or [],
        'languages': cv.languages or [],
        'awards': cv.awards or [],
        'references': cv.references or [],
    }


def _letter_snapshot(letter):
    return {
        'letter_type': letter.letter_type or 'cover',
        'title': letter.title or '',
        'template': letter.template or 'classic',
        'design': letter.design or {},
        'sender_location': letter.sender_location or '',
        'sender_headline': letter.sender_headline or '',
        'recipient_name': letter.recipient_name or '',
        'recipient_title': letter.recipient_title or '',
        'company': letter.company or '',
        'body': letter.body or '',
        'sender_name': letter.sender_name or '',
        'sender_email': letter.sender_email or '',
        'sender_phone': letter.sender_phone or '',
    }


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_cv_list_create(request):
    if request.method == 'GET':
        cvs = _search_sort(request, CV.objects.filter(user=request.user), ('title', 'full_name', 'headline'))
        if request.query_params.get('preview'):
            # Everything a thumbnail needs, minus the photo (kept out of lists for size).
            return _list_response(request, cvs.defer('photo'), CVPreviewSerializer)
        return _list_response(request, cvs.only(*CVListSerializer.LIST_ONLY), CVListSerializer)
    # POST
    ser = CVSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    cv = ser.save(user=request.user)
    CVRevision.objects.create(cv=cv, snapshot=_cv_snapshot(cv))
    # Tailored copies keep the user's own Word design: {"source_from": <their CV id>}.
    src = request.data.get('source_from')
    if src:
        _copy_source(CV.objects.filter(user=request.user, pk=src).first(), cv)
    return Response(CVSerializer(cv).data, status=status.HTTP_201_CREATED)


@api_view(['GET', 'PUT', 'PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def api_cv_detail(request, pk):
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    if request.method == 'GET':
        return Response(CVSerializer(cv, context={'request': request}).data)
    if request.method in ('PUT', 'PATCH'):
        ser = CVSerializer(cv, data=request.data, partial=(request.method == 'PATCH'))
        ser.is_valid(raise_exception=True)
        ser.save()
        CVRevision.objects.create(cv=cv, snapshot=_cv_snapshot(cv))
        return Response(ser.data)
    cv.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


def _copy_source(src, dst):
    """Give `dst` its own copy of `src`'s Word file (deleting one CV never breaks another)."""
    if not src or not src.source_name:
        return
    sf = CVSourceFile.objects.filter(cv=src).first()
    if not sf:
        return
    CVSourceFile.objects.update_or_create(cv=dst, defaults={'data': bytes(sf.data), 'snapshot': sf.snapshot})
    CV.objects.filter(pk=dst.pk).update(source_name=src.source_name)
    dst.source_name = src.source_name


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_cv_export_original(request, pk):
    """
    The CV in the user's own Word design: their uploaded .docx with changed text swapped in.
    ?check=1 returns only the report ({applied, skipped}) so the app can say what was not placed.
    """
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    sf = CVSourceFile.objects.filter(cv=cv).first()
    if not sf:
        return Response({'error': 'This CV has no Word file of yours saved. Import a .docx with "Keep my design" on.'},
                        status=status.HTTP_404_NOT_FOUND)
    data = CVSerializer(cv).data
    design = cv.design or {}
    try:
        content, report = docx_format.render(bytes(sf.data), sf.snapshot, data,
                                             section_order_changed=bool(design.get('section_order')))
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception('Original-format export failed for CV %s', cv.pk)
        return Response({'error': 'We could not build your Word file. Download a CareerDocs template instead.'},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    if request.query_params.get('check'):
        return Response(report)
    from django.http import HttpResponse
    base = re.sub(r'[^\w\- ]+', '', (cv.title or cv.full_name or 'CV')).strip().replace(' ', '_') or 'CV'
    resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    resp['Content-Disposition'] = f'attachment; filename="{base[:80]}.docx"'
    return resp


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_cv_duplicate(request, pk):
    """Clone an existing CV. Returns the new CV."""
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    data = CVSerializer(cv, context={'request': request}).data
    for k in ('id', 'created_at', 'updated_at', 'template_display', 'share_url', 'share_token'):
        data.pop(k, None)
    data['title'] = (data.get('title') or 'My CV') + ' (Copy)'
    ser = CVSerializer(data=data)
    ser.is_valid(raise_exception=True)
    new_cv = ser.save(user=request.user)
    _copy_source(cv, new_cv)
    return Response(CVSerializer(new_cv).data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_cv_revisions(request, pk):
    """List revision history for a CV."""
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    revs = CVRevision.objects.filter(cv=cv)[:50]
    return Response([{'id': r.id, 'created_at': r.created_at} for r in revs])


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_cv_revert(request, pk, rev_id):
    """Revert CV to a previous revision."""
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    rev = CVRevision.objects.filter(cv=cv, pk=rev_id).first()
    if not rev:
        return Response({'error': 'Revision not found'}, status=status.HTTP_404_NOT_FOUND)
    snap = rev.snapshot
    for k, v in snap.items():
        setattr(cv, k, v)
    cv.save()
    CVRevision.objects.create(cv=cv, snapshot=_cv_snapshot(cv))
    return Response(CVSerializer(cv, context={'request': request}).data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_cv_export_pdf(request, pk):
    from django.http import HttpResponse
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        buffer = build_cv_pdf(cv)
        pdf_bytes = buffer.getvalue()
    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    filename = f"{cv.title.replace(' ', '_')}_CV.pdf"
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp['Content-Length'] = len(pdf_bytes)
    return resp


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_cv_export_docx(request, pk):
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    from django.http import HttpResponse
    import re
    try:
        buffer = build_cv_docx(cv)
        docx_bytes = buffer.getvalue()
    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    safe_name = re.sub(r'[^\w\-.]', '_', cv.title or 'CV')[:100] + '_CV.docx'
    resp = HttpResponse(docx_bytes, content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    resp['Content-Disposition'] = f'attachment; filename="{safe_name}"'
    resp['Content-Length'] = len(docx_bytes)
    return resp


@api_view(['POST', 'DELETE'])
@permission_classes([IsAuthenticated])
def api_cv_share(request, pk):
    """Enable (POST) or disable (DELETE) public sharing for a CV."""
    import secrets
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    if request.method == 'POST':
        cv.share_token = secrets.token_urlsafe(24)[:32]
        cv.save()
        return Response(CVSerializer(cv, context={'request': request}).data)
    cv.share_token = None
    cv.save()
    return Response(CVSerializer(cv, context={'request': request}).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def api_cv_public(request, token):
    """Public read-only view of a CV by share token."""
    cv = CV.objects.filter(share_token=token).first()
    if not cv:
        return Response({'error': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    return Response(CVSerializer(cv, context={'request': request}).data)


# ---------- Letters ----------
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_letter_list_create(request):
    if request.method == 'GET':
        letters = _search_sort(request, Letter.objects.filter(user=request.user), ('title', 'company', 'recipient_name'))
        if request.query_params.get('preview'):
            return _list_response(request, letters, LetterSerializer)
        return _list_response(request, letters.only(*LetterListSerializer.LIST_ONLY), LetterListSerializer)
    ser = LetterSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    letter = ser.save(user=request.user)
    LetterRevision.objects.create(letter=letter, snapshot=_letter_snapshot(letter))
    return Response(LetterSerializer(letter).data, status=status.HTTP_201_CREATED)


@api_view(['GET', 'PUT', 'PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def api_letter_detail(request, pk):
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    if request.method == 'GET':
        return Response(LetterSerializer(letter).data)
    if request.method in ('PUT', 'PATCH'):
        ser = LetterSerializer(letter, data=request.data, partial=(request.method == 'PATCH'))
        ser.is_valid(raise_exception=True)
        ser.save()
        LetterRevision.objects.create(letter=letter, snapshot=_letter_snapshot(letter))
        return Response(ser.data)
    letter.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_letter_duplicate(request, pk):
    """Clone an existing letter. Returns the new letter."""
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    data = LetterSerializer(letter).data
    for k in ('id', 'created_at', 'updated_at', 'letter_type_display'):
        data.pop(k, None)
    data['title'] = (data.get('title') or '') + ' (Copy)'
    ser = LetterSerializer(data=data)
    ser.is_valid(raise_exception=True)
    new_letter = ser.save(user=request.user)
    return Response(LetterSerializer(new_letter).data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_letter_revisions(request, pk):
    """List revision history for a letter."""
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    revs = LetterRevision.objects.filter(letter=letter)[:50]
    return Response([{'id': r.id, 'created_at': r.created_at} for r in revs])


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_letter_revert(request, pk, rev_id):
    """Revert letter to a previous revision."""
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    rev = LetterRevision.objects.filter(letter=letter, pk=rev_id).first()
    if not rev:
        return Response({'error': 'Revision not found'}, status=status.HTTP_404_NOT_FOUND)
    snap = rev.snapshot
    for k, v in snap.items():
        setattr(letter, k, v)
    letter.save()
    LetterRevision.objects.create(letter=letter, snapshot=_letter_snapshot(letter))
    return Response(LetterSerializer(letter).data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_letter_export_pdf(request, pk):
    from django.http import HttpResponse
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        buffer = build_letter_pdf(letter)
        pdf_bytes = buffer.getvalue()
    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    filename = f"{letter.get_letter_type_display().replace(' ', '_')}_{letter.pk}.pdf"
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp['Content-Length'] = len(pdf_bytes)
    return resp


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_letter_export_docx(request, pk):
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    from django.http import HttpResponse
    import re
    try:
        buffer = build_letter_docx(letter)
        docx_bytes = buffer.getvalue()
    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    safe_name = re.sub(r'[^\w\-.]', '_', letter.get_letter_type_display() or 'Letter')[:80] + f'_{letter.pk}.docx'
    resp = HttpResponse(docx_bytes, content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    resp['Content-Disposition'] = f'attachment; filename="{safe_name}"'
    resp['Content-Length'] = len(docx_bytes)
    return resp


# ---------- AI ----------
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_enhance(request):
    context = request.data.get('context', '')
    text = request.data.get('text', '')
    field_hint = request.data.get('field_hint', '')
    if not text:
        return Response({'error': 'text required'}, status=400)
    result = deepseek_enhance_text(context, text, field_hint)
    return Response({'enhanced': result})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_edit(request):
    """
    Body: {kind: 'cv' | 'letter', doc: {...the open document...}, instruction}.
    Returns {changes, summary, note, changed, new_numbers}; nothing is saved.
    """
    kind = 'letter' if request.data.get('kind') == 'letter' else 'cv'
    try:
        result = ai_edit.edit(kind, request.data.get('doc'), request.data.get('instruction'))
    except ai_edit.EditError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except AIUnavailable as exc:
        return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response(result)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_suggest(request):
    text = request.data.get('text', '')
    avoid = request.data.get('avoid_repetition_of', '')
    if not text:
        return Response({'error': 'text required'}, status=400)
    result = deepseek_suggest_alternatives(text, avoid)
    return Response({'alternatives': result})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_generate_letter(request):
    letter_type = request.data.get('letter_type', 'cover')
    context = request.data.get('context', {})
    result = deepseek_generate_letter_body(letter_type, context)
    return Response({'body': result})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_write_email(request):
    """Write full email (subject + body) from situation description. For right-side email assistant."""
    situation = request.data.get('situation', '') or request.data.get('prompt', '')
    if not situation.strip():
        return Response({'error': 'situation or prompt required'}, status=400)
    result = deepseek_write_email(situation.strip())
    return Response(result)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_help(request):
    """Answer questions about the app. For left-side help chatbot."""
    question = request.data.get('question', '') or request.data.get('message', '')
    if not question.strip():
        return Response({'error': 'question required'}, status=400)
    answer = deepseek_help_answer(question.strip())
    return Response({'answer': answer or 'I could not generate an answer. Please try rephrasing.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_tailor_cv(request):
    """Tailor a CV to a job description. Accepts cv (object or id), job_description."""
    cv_data = request.data.get('cv')
    cv_id = request.data.get('cv_id')
    job_description = (request.data.get('job_description') or '').strip()
    if not job_description:
        return Response({'error': 'job_description required'}, status=400)
    if not cv_data and cv_id:
        cv = CV.objects.filter(user=request.user, pk=cv_id).first()
        if cv:
            cv_data = CVSerializer(cv).data
    if not cv_data:
        return Response({'error': 'cv or cv_id required'}, status=400)
    data = {
        k: v for k, v in cv_data.items()
        if k in ('summary', 'experience', 'education', 'skills', 'full_name',
                 'experience_structured', 'education_structured', 'skills_structured',
                 'certifications', 'projects')
    }
    result = deepseek_tailor_cv(data, job_description)
    return Response({'suggestions': result or 'Could not generate suggestions. Try again.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_tailor_letter(request):
    """
    Generate a tailored cover letter body. With cv_id the whole CV is used (best); otherwise
    cv_summary (free text). Optional: company, recipient, job_title.
    """
    cv_summary = (request.data.get('cv_summary') or '').strip()
    job_description = (request.data.get('job_description') or '').strip()
    company = (request.data.get('company') or '').strip()
    recipient = (request.data.get('recipient') or '').strip()
    if not job_description:
        return Response({'error': 'job_description required'}, status=400)
    cv = CV.objects.filter(user=request.user, pk=request.data.get('cv_id')).first() if request.data.get('cv_id') else None
    if cv:
        result = deepseek_cover_letter_from_cv(
            CVSerializer(cv).data, job_description, company,
            (request.data.get('job_title') or '').strip(), recipient)
        return Response({'body': result or 'Could not generate letter. Try again.'})
    if not cv_summary:
        return Response({'error': 'cv_summary required'}, status=400)
    result = deepseek_tailor_cover_letter(cv_summary, job_description, company, recipient)
    return Response({'body': result or 'Could not generate letter. Try again.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_ai_ats(request):
    """ATS optimization: analyze CV against job description."""
    cv_data = request.data.get('cv')
    cv_id = request.data.get('cv_id')
    job_description = (request.data.get('job_description') or '').strip()
    if not job_description:
        return Response({'error': 'job_description required'}, status=400)
    if not cv_data and cv_id:
        cv = CV.objects.filter(user=request.user, pk=cv_id).first()
        if cv:
            cv_data = CVSerializer(cv).data
    if not cv_data:
        return Response({'error': 'cv or cv_id required'}, status=400)
    data = {k: v for k, v in cv_data.items() if k in (
        'summary', 'experience', 'education', 'skills',
        'experience_structured', 'education_structured', 'skills_structured',
        'certifications', 'projects', 'full_name'
    )}
    result = deepseek_ats_analyze(data, job_description)
    return Response({'report': result or 'Could not analyze. Try again.'})


# ---------- Applications ----------
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def api_applications(request):
    if request.method == 'GET':
        apps = (
            Application.objects.filter(user=request.user)
            .select_related('cv', 'letter')
            .defer(*[f'cv__{f}' for f in _HEAVY_CV_FIELDS], 'letter__body', 'job_description')
        )
        apps = _search_sort(request, apps, ('job_title', 'company', 'notes'))
        st = request.query_params.get('status')
        if st:
            apps = apps.filter(status__in=st.split(','))
        return _list_response(request, apps, ApplicationListSerializer)
    data = request.data.copy()
    cv_id = data.get('cv')
    letter_id = data.get('letter')
    if cv_id is not None and not CV.objects.filter(user=request.user, pk=cv_id).exists():
        data['cv'] = None
    if letter_id is not None and not Letter.objects.filter(user=request.user, pk=letter_id).exists():
        data['letter'] = None
    ser = ApplicationSerializer(data=data)
    ser.is_valid(raise_exception=True)
    app = ser.save(user=request.user)
    return Response(ApplicationSerializer(app).data, status=status.HTTP_201_CREATED)


@api_view(['GET', 'PUT', 'PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def api_application_detail(request, pk):
    app = Application.objects.filter(user=request.user, pk=pk).select_related('cv', 'letter').first()
    if not app:
        return Response(status=status.HTTP_404_NOT_FOUND)
    if request.method == 'GET':
        return Response(ApplicationSerializer(app).data)
    if request.method in ('PUT', 'PATCH'):
        ser = ApplicationSerializer(app, data=request.data, partial=(request.method == 'PATCH'))
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)
    app.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


# ---------- Send by email ----------
# Every send goes through _deliver: from the user's connected Gmail when they pick one, otherwise from
# the CareerDocs address with Reply-To set to the user so replies still reach them.

class _SendError(Exception):
    def __init__(self, message, http_status=400, code='invalid', reconnect=False):
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.reconnect = reconnect


def _send_error_response(exc):
    return Response({'error': str(exc), 'code': exc.code, 'reconnect': exc.reconnect}, status=exc.http_status)


def _sender_name(user):
    profile = Profile.objects.filter(user=user).only('full_name').first()
    return (profile.full_name if profile and profile.full_name else user.get_full_name() or '').strip()


def _reply_to_address(user):
    profile = Profile.objects.filter(user=user).only('email').first()
    return (profile.email if profile and profile.email else user.email or '').strip()


def _resolve_application(request):
    app_id = request.data.get('application')
    if app_id in (None, '', 'null'):
        return None
    try:
        app_id = int(app_id)
    except (TypeError, ValueError):
        raise _SendError('Unknown application.')
    app = Application.objects.filter(user=request.user, pk=app_id).first()
    if not app:
        raise _SendError('Unknown application.')
    return app


def _deliver(request, msg, application=None):
    """Send msg (EmailMessage without from_email). Returns a dict for the API response."""
    from email.utils import formataddr
    from django.conf import settings
    from . import gmail

    acct_id = request.data.get('from_account')
    gmail_ids = {'id': '', 'threadId': ''}
    if acct_id not in (None, '', 'default', 'null'):
        acct = GmailAccount.objects.filter(user=request.user, pk=acct_id).first() if str(acct_id).isdigit() else None
        if not acct:
            raise _SendError('That sending address is no longer connected. Pick another in From.')
        if acct.needs_reconnect:
            raise _SendError(f'Reconnect {acct.email} in Settings to send from it.', 409, 'reconnect', True)
        name = _sender_name(request.user)
        msg.from_email = formataddr((name, acct.email)) if name else acct.email
        try:
            gmail_ids = gmail.send_message(acct, msg)
        except gmail.GmailError as exc:
            raise _SendError(str(exc), 409 if exc.reconnect else 502, exc.code, exc.reconnect) from exc
        sent_from = acct.email
        via = 'gmail'
    else:
        msg.from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', None) or 'noreply@careerdocs.local'
        reply_to = _reply_to_address(request.user)
        if reply_to:
            msg.reply_to = [reply_to]
        try:
            msg.send()
        except Exception as exc:
            raise _SendError('The email could not be sent. Please try again in a moment.', 502, 'send_failed') from exc
        sent_from = ''
        via = 'careerdocs'

    result = {'ok': True, 'message': 'Email sent.', 'via': via, 'sent_from': sent_from,
              'gmail_thread_id': gmail_ids.get('threadId', '')}
    if application is not None:
        _record_sent(application, 'gmail_api' if via == 'gmail' else 'careerdocs', (msg.to or [''])[0],
                     msg.subject, sent_from, gmail_ids.get('id', ''), gmail_ids.get('threadId', ''))
        result['application'] = ApplicationSerializer(application).data
    return result


def _record_sent(application, via, to_email, subject, sent_from='', message_id='', thread_id=''):
    """Remember the email on the job and move a Saved job to Applied."""
    application.email_sent_at = timezone.now()
    application.email_sent_via = via
    application.email_sent_from = sent_from
    application.email_sent_to = (to_email or '')[:254]
    application.email_subject = (subject or '')[:300]
    application.gmail_message_id = message_id
    application.gmail_thread_id = thread_id
    fields = ['email_sent_at', 'email_sent_via', 'email_sent_from', 'email_sent_to', 'email_subject',
              'gmail_message_id', 'gmail_thread_id', 'updated_at']
    if application.status == 'draft':
        application.status = 'applied'
        fields.append('status')
    application.save(update_fields=fields)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_application_mark_sent(request, pk):
    """The user sent the email themselves (Open in Gmail). Record it like a CareerDocs send."""
    app = Application.objects.filter(user=request.user, pk=pk).first()
    if not app:
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        to_email = _valid_recipient(request.data.get('to_email'))
    except _SendError as exc:
        return _send_error_response(exc)
    _record_sent(app, 'gmail_compose', to_email, (request.data.get('subject') or '').strip())
    return Response(ApplicationSerializer(app).data)


def _valid_recipient(value):
    from django.core.validators import validate_email
    value = (value or '').strip()
    try:
        validate_email(value)
    except DjangoValidationError:
        raise _SendError('Enter a valid recipient email.')
    return value


def _single_doc_send(request, filename, pdf_buffer, default_subject, default_message):
    from django.core.mail import EmailMessage
    to_email = _valid_recipient(request.data.get('to_email'))
    application = _resolve_application(request)
    subject = (request.data.get('subject') or '').strip() or default_subject
    message = (request.data.get('message') or '').strip() or default_message
    msg = EmailMessage(subject=subject[:300], body=message, to=[to_email])
    msg.attach(filename, pdf_buffer.getvalue(), 'application/pdf')
    return _deliver(request, msg, application)


def _compose_and_send(request):
    """Build email with optional doc attachments (CV/letter PDFs) and uploaded files."""
    from django.core.mail import EmailMessage
    import json as _json

    to_email = _valid_recipient(request.data.get('to_email'))
    application = _resolve_application(request)
    subject = (request.data.get('subject') or '').strip() or 'Message from CareerDocs'
    body = (request.data.get('body') or '').strip() or 'Please see the attached documents.'
    msg = EmailMessage(subject=subject[:300], body=body, to=[to_email])

    attachments_json = request.data.get('attachments') or '[]'
    try:
        attachments = _json.loads(attachments_json) if isinstance(attachments_json, str) else attachments_json
    except ValueError:
        attachments = []
    for item in attachments if isinstance(attachments, list) else []:
        typ = (item.get('type') or item.get('doc_type') or '').lower()
        doc_id = item.get('id')
        if not doc_id:
            continue
        if typ == 'cv':
            cv = CV.objects.filter(user=request.user, pk=doc_id).first()
            if cv:
                buf = build_cv_pdf(cv)
                name = f"{(cv.title or 'CV').replace(' ', '_')}_CV.pdf"
                msg.attach(name, buf.getvalue(), 'application/pdf')
        elif typ == 'letter':
            letter = Letter.objects.filter(user=request.user, pk=doc_id).first()
            if letter:
                buf = build_letter_pdf(letter)
                name = f"{letter.get_letter_type_display().replace(' ', '_')}_{letter.pk}.pdf"
                msg.attach(name, buf.getvalue(), 'application/pdf')

    for f in request.FILES.getlist('files') or request.FILES.getlist('file') or []:
        name = getattr(f, 'name', None) or 'attachment'
        ctype = getattr(f, 'content_type', None) or 'application/octet-stream'
        msg.attach(name, f.read(), ctype)

    return _deliver(request, msg, application)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_cv_send_email(request, pk):
    cv = CV.objects.filter(user=request.user, pk=pk).first()
    if not cv:
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        return Response(_single_doc_send(
            request, f"{cv.title.replace(' ', '_')}_CV.pdf", build_cv_pdf(cv),
            f'CV: {cv.full_name or cv.title}', 'Please find my CV attached.'))
    except _SendError as exc:
        return _send_error_response(exc)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_letter_send_email(request, pk):
    letter = Letter.objects.filter(user=request.user, pk=pk).first()
    if not letter:
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        return Response(_single_doc_send(
            request, f"{letter.get_letter_type_display().replace(' ', '_')}_{letter.pk}.pdf", build_letter_pdf(letter),
            f"{letter.get_letter_type_display()}: {letter.title or 'Letter'}", 'Please find my letter attached.'))
    except _SendError as exc:
        return _send_error_response(exc)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_compose_email(request):
    """
    Send one email: to_email, subject, body, optional attachments (JSON array of {type, id}),
    optional uploads ('files'), optional from_account (GmailAccount id) and application (id).
    """
    try:
        return Response(_compose_and_send(request))
    except _SendError as exc:
        return _send_error_response(exc)


# ---------- Connected Gmail ----------
def _gmail_account_json(acct):
    return {
        'id': acct.id, 'email': acct.email, 'needs_reconnect': acct.needs_reconnect,
        'connected_at': acct.connected_at, 'last_used_at': acct.last_used_at,
    }


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_gmail_accounts(request):
    from . import gmail
    accounts = GmailAccount.objects.filter(user=request.user)
    return Response({
        'available': gmail.is_configured(),
        'accounts': [_gmail_account_json(a) for a in accounts],
        'default_reply_to': _reply_to_address(request.user),
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_gmail_connect(request):
    from . import gmail
    try:
        return Response({'url': gmail.build_connect_url(request.user)})
    except gmail.GmailError as exc:
        return Response({'error': str(exc), 'code': exc.code}, status=400)


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def api_gmail_account_detail(request, pk):
    from . import gmail
    acct = GmailAccount.objects.filter(user=request.user, pk=pk).first()
    if not acct:
        return Response(status=status.HTTP_404_NOT_FOUND)
    gmail.disconnect(acct)
    return Response(status=status.HTTP_204_NO_CONTENT)


# ---------- Import ----------
@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser])
def api_cv_import(request):
    """Upload a .docx or .pdf CV; returns a new CV with the content structured into fields."""
    upload = request.FILES.get('file')
    if not upload:
        return Response({'error': 'Choose a Word (.docx) or PDF file to import.'}, status=status.HTTP_400_BAD_REQUEST)
    keep = str(request.data.get('keep_format') or '').lower() in ('1', 'true', 'yes')
    raw = b''
    if keep and upload.size <= cv_import.MAX_BYTES:
        raw = upload.read()
        upload.seek(0)
        if raw[:2] != b'PK':  # only Word files can be edited in place
            raw = b''
    try:
        fields, method = cv_import.import_cv(upload)
    except cv_import.ImportError_ as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    template = request.data.get('template')
    fields['template'] = template if template in TEMPLATE_IDS else 'classic'
    accent = (request.data.get('accent') or '').strip()
    fields['design'] = {'accent': accent} if accent else {}
    base = (upload.name or 'CV').rsplit('.', 1)[0][:60]
    fields['title'] = f"{fields.get('full_name') or base} CV"[:200]
    ser = CVSerializer(data=fields)
    if not ser.is_valid():
        # Drop whatever the parser got wrong rather than failing the whole import.
        for bad in ser.errors:
            fields.pop(bad, None)
        ser = CVSerializer(data=fields)
        ser.is_valid(raise_exception=True)
    cv = ser.save(user=request.user)
    CVRevision.objects.create(cv=cv, snapshot=_cv_snapshot(cv))
    if raw:
        CVSourceFile.objects.create(cv=cv, data=raw, snapshot=docx_format.snapshot(CVSerializer(cv).data))
        cv.source_name = (upload.name or 'CV.docx')[:200]
        cv.save(update_fields=['source_name'])
    found = [k for k in ('experience_structured', 'education_structured', 'skills_structured') if fields.get(k)]
    return Response({
        'cv': CVSerializer(cv, context={'request': request}).data,
        'method': method,
        'found': found,
    }, status=status.HTTP_201_CREATED)


# ---------- Tailor a CV to one job ----------
@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def api_tailor_advert(request):
    """
    Read a job advert from {url}, {text} or a multipart `file` (PDF, DOCX, TXT, HTML).
    Images are OCR'd in the browser and arrive as text. Returns {text, source, job}.
    """
    upload = request.FILES.get('file')
    url = (request.data.get('url') or '').strip()
    text = (request.data.get('text') or '').strip()
    source = 'text'
    try:
        if upload:
            text, source = job_advert.read_file(upload), 'file'
        elif url:
            page = job_advert.fetch_url(url)
            text, source = page['text'], page['source']
        else:
            text = job_advert.tidy(text)[:job_advert.MAX_TEXT]
            if len(text) < job_advert.MIN_TEXT:
                raise job_advert.AdvertError('Paste the full advert: the role, what you would do and what they ask for.')
        job = job_advert.analyze(text)
    except job_advert.AdvertError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except AIUnavailable as exc:
        return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response({'text': text, 'source': source, 'job': job})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def api_tailor_run(request):
    """
    Body: {cv_id, job_text, job?}. Returns reviewable changes; nothing is saved.
    The client applies the accepted ones and saves a new CV through POST /cvs/.
    """
    cv = CV.objects.filter(user=request.user, pk=request.data.get('cv_id')).first()
    if not cv:
        return Response({'error': 'Choose one of your CVs first.'}, status=status.HTTP_400_BAD_REQUEST)
    job_text = job_advert.tidy(request.data.get('job_text') or '')[:job_advert.MAX_TEXT]
    if len(job_text) < job_advert.MIN_TEXT:
        return Response({'error': 'Add the job advert first.'}, status=status.HTTP_400_BAD_REQUEST)
    cv_data = CVSerializer(cv).data
    if not (cv_data.get('summary') or cv_data.get('experience_structured') or cv_data.get('experience')
            or cv_data.get('projects')):
        return Response({'error': 'This CV is almost empty. Add your experience or a summary, then tailor it.'},
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        job = request.data.get('job')
        if not isinstance(job, dict) or not job.get('keywords'):
            job = job_advert.analyze(job_text)
        result = tailor_service.tailor(cv_data, job, job_text)
    except job_advert.AdvertError as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except AIUnavailable as exc:
        return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    if not result['changes']:
        return Response({'error': 'The AI did not suggest any changes. Try again, or check the advert text.'},
                        status=status.HTTP_502_BAD_GATEWAY)
    return Response({'job': job, **result})


# ---------- Home + search ----------
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_home(request):
    """Everything the dashboard needs in one request."""
    user = request.user
    cvs = CV.objects.filter(user=user).defer('photo')
    letters = Letter.objects.filter(user=user)
    apps = Application.objects.filter(user=user)
    by_status = dict(apps.values_list('status').annotate(n=Count('id')))
    today = timezone.localdate()
    upcoming = apps.filter(deadline__gte=today).exclude(status__in=('rejected', 'withdrawn', 'offer')).order_by('deadline')[:5]
    profile = Profile.objects.filter(user=user).first()
    checks = {
        'profile': bool(profile and profile.full_name and profile.phone and profile.location),
        'cv': cvs.exists(),
        'letter': letters.exists(),
        'application': apps.exists(),
        'shared': cvs.filter(share_token__isnull=False).exists(),
    }
    return Response({
        'name': (profile.full_name if profile else '') or user.username,
        'counts': {'cvs': cvs.count(), 'letters': letters.count(), 'applications': apps.count()},
        'pipeline': {k: by_status.get(k, 0) for k, _ in Application.STATUS_CHOICES},
        'recent_cvs': CVPreviewSerializer(cvs.order_by('-updated_at')[:4], many=True).data,
        'recent_letters': LetterSerializer(letters.order_by('-updated_at')[:3], many=True).data,
        'upcoming': ApplicationSerializer(upcoming.select_related('cv', 'letter'), many=True).data,
        'checklist': checks,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_search(request):
    """Quick search for the command palette."""
    q = (request.query_params.get('q') or '').strip()
    if len(q) < 2:
        return Response({'cvs': [], 'letters': [], 'applications': []})
    u = request.user
    cvs = CV.objects.filter(user=u).filter(Q(title__icontains=q) | Q(full_name__icontains=q) | Q(headline__icontains=q))
    letters = Letter.objects.filter(user=u).filter(Q(title__icontains=q) | Q(company__icontains=q) | Q(recipient_name__icontains=q))
    apps = Application.objects.filter(user=u).filter(Q(job_title__icontains=q) | Q(company__icontains=q))
    return Response({
        'cvs': list(cvs.values('id', 'title', 'template', 'updated_at')[:6]),
        'letters': list(letters.values('id', 'title', 'letter_type', 'company', 'updated_at')[:6]),
        'applications': list(apps.values('id', 'job_title', 'company', 'status')[:6]),
    })
