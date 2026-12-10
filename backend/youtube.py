"""YouTube Studio Camoufox browser automation, human-like interaction, 1/day scheduling, and duplicate memory."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import random
import re
import threading
import time
from . import store

UPLOAD_HOOK = None
_BROWSER_LOCK = threading.Lock()
_MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}


def parse_studio_dates(texts):
    """Extract YYYY-MM-DD dates from English/Vietnamese YouTube Studio schedule labels."""
    found = set()
    for raw in texts or []:
        text = str(raw or '')
        for m in re.finditer(r'\b(20\d{2})-(\d{1,2})-(\d{1,2})\b', text):
            try:
                found.add(date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat())
            except ValueError:
                pass
        for m in re.finditer(r'\b([A-Za-z]{3})\s+(\d{1,2}),\s*(20\d{2})\b', text):
            month = _MONTHS.get(m.group(1).lower())
            if month:
                try:
                    found.add(date(int(m.group(3)), month, int(m.group(2))).isoformat())
                except ValueError:
                    pass
        for m in re.finditer(r'\b(\d{1,2})\s+thg\s+(\d{1,2}),?\s*(20\d{2})\b', text, re.I):
            try:
                found.add(date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat())
            except ValueError:
                pass
        for m in re.finditer(r'\b(\d{1,2})/(\d{1,2})/(20\d{2})\b', text):
            try:
                found.add(date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat())
            except ValueError:
                pass
    return found


_VI_ONLY_RE = re.compile(r'[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]', re.I)


def _is_clean_english_summary(text, summary_vi=''):
    cleaned = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not cleaned:
        return False
    if summary_vi and cleaned.casefold() == re.sub(r'\s+', ' ', str(summary_vi)).strip().casefold():
        return False
    return not _VI_ONLY_RE.search(cleaned)


def _english_topic_fallback(en_targets):
    if len(en_targets) == 1:
        return f'Learn how to say "{en_targets[0]}" in Vietnamese.'
    if en_targets:
        return 'Learn Vietnamese phrases: ' + ', '.join(en_targets[:3]) + '.'
    return 'Vietnamese Language Lesson'


def ensure_english_summary(project, context=None):
    """Ensure plan.summary_en exists for older projects by translating plan.summary once via Vilao."""
    from .media import Cancelled
    from . import providers
    plan = project.get('plan') or {}
    summary_vi = re.sub(r'\s+', ' ', str(plan.get('summary') or '')).strip()
    if _is_clean_english_summary(plan.get('summary_en'), summary_vi) or not summary_vi:
        return project
    try:
        translated = providers.translate_summary_en(summary_vi, plan.get('lessons') or [], context=context)
    except Cancelled:
        raise
    except Exception:
        return project
    translated = re.sub(r'\s+', ' ', str(translated or '')).strip()
    if not _is_clean_english_summary(translated, summary_vi):
        return project
    updated_plan = {**plan, 'summary_en': translated}
    if project.get('id'):
        return store.update(project['id'], plan=updated_plan)
    return {**project, 'plan': updated_plan}


def build_youtube_metadata(project):
    """Build YouTube title ('Learn vietnamese: <lesson> #learnvietnamese') and English-only lesson description."""
    plan = project.get('plan') or {}
    lessons = plan.get('lessons') or []
    opts = project.get('options') or {}
    meta = project.get('metadata') or {}
    is_short = opts.get('ratio') == '9:16' or (opts.get('ratio') == 'original' and meta.get('height', 0) > meta.get('width', 0))
    prefix = 'Learn vietnamese: '
    tags = '#learnvietnamese #shorts' if is_short else '#learnvietnamese'
    budget = 100 - len(prefix) - len(tags) - 1
    en_targets = []
    for item in lessons:
        val = re.sub(r'\s+', ' ', str(item.get('en') or '')).strip()
        if val and val not in en_targets:
            en_targets.append(val)
    if en_targets:
        chosen = en_targets[0]
        for nxt in en_targets[1:]:
            if len(chosen) + 3 + len(nxt) <= budget:
                chosen = f'{chosen} · {nxt}'
            else:
                break
    else:
        chosen = 'Vietnamese Language Lesson'
    if len(chosen) > budget:
        words = chosen[:budget].rsplit(' ', 1)[0].strip()
        chosen = words or chosen[:budget].strip()
    video_title = f'{prefix}{chosen} {tags}'[:100]

    lines = []
    summary_en = re.sub(r'\s+', ' ', str(plan.get('summary_en') or '')).strip()
    topic = summary_en if _is_clean_english_summary(summary_en) else _english_topic_fallback(en_targets)
    lines.append(f'Topic: {topic}')
    lines.append('')

    phrase_lines = []
    for item in lessons:
        vi = re.sub(r'\s+', ' ', str(item.get('vi') or '')).strip()
        en = re.sub(r'\s+', ' ', str(item.get('en') or '')).strip()
        if vi or en:
            phrase_lines.append(f'- {vi} — {en}' if vi and en else f'- {vi or en}')
        for ch in item.get('chunks') or []:
            cvi = re.sub(r'\s+', ' ', str(ch.get('vi') or '')).strip()
            cen = re.sub(r'\s+', ' ', str(ch.get('en') or '')).strip()
            if cvi or cen:
                phrase_lines.append(f'  • {cvi}: {cen}' if cvi and cen else f'  • {cvi or cen}')
    if phrase_lines:
        lines.append('In this lesson:')
        lines.extend(phrase_lines)
    else:
        lines.append('Practice Vietnamese pronunciation and everyday phrases in this lesson.')

    lines.append('')
    lines.append('Practice listening and speaking along with the lesson. Subscribe to Vietnamese with Vinh for daily Vietnamese lessons!')
    lines.append('')
    desc_tags = '#learnvietnamese #vietnamese #vietnameselanguage #vietnameselesson' + (' #shorts' if is_short else '')
    lines.append(desc_tags)
    return video_title, '\n'.join(lines)[:5000]


def profile_dir():
    path = store.data_root().resolve() / 'runtime' / 'youtube-camoufox-profile'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _fingerprint_path():
    return profile_dir() / 'camoufox-fingerprint.json'


def _load_or_create_fingerprint_preset():
    fp_file = _fingerprint_path()
    if fp_file.is_file():
        try:
            saved = json.loads(fp_file.read_text(encoding='utf-8'))
            if isinstance(saved, dict) and saved:
                return saved
        except Exception:
            pass
    from camoufox.fingerprints import get_random_preset, load_presets
    from camoufox.pkgman import installed_verstr

    try:
        ff_ver = installed_verstr().split('.', 1)[0]
    except Exception:
        ff_ver = None
    preset = None
    try:
        all_presets = load_presets(ff_ver) or {}
        win_presets = (all_presets.get('presets') or {}).get('windows') or []
        desktop = [
            p for p in win_presets
            if isinstance(p, dict)
            and 1280 <= ((p.get('screen') or {}).get('width') or 0) <= 1920
            and 720 <= ((p.get('screen') or {}).get('height') or 0) <= 1080
        ]
        if desktop:
            preset = random.choice(desktop)
    except Exception:
        preset = None
    if preset is None:
        preset = get_random_preset(os='windows', ff_version=ff_ver)
    if isinstance(preset, dict) and preset:
        store.atomic_json(fp_file, preset)
        return preset
    return None


def _ensure_camoufox_ready():
    try:
        from camoufox import pkgman
        from camoufox.sync_api import Camoufox  # noqa: F401
    except ImportError as exc:
        raise RuntimeError('Chưa cài thư viện Camoufox. Hãy chạy `pip install camoufox` trước khi đăng YouTube.') from exc
    try:
        exe = pkgman.camoufox_path(download_if_missing=False)
    except Exception as exc:
        raise RuntimeError('Chưa tải trình duyệt Camoufox. Hãy chạy `python -m camoufox fetch` để cài đặt Camoufox trước khi đăng YouTube.') from exc
    if not exe or not Path(exe).exists():
        raise RuntimeError('Không tìm thấy file chạy Camoufox. Hãy chạy `python -m camoufox fetch` để cài đặt Camoufox.')
    return exe


@contextmanager
def _launch_persistent(headless=False):
    _ensure_camoufox_ready()
    from camoufox.sync_api import Camoufox

    preset = _load_or_create_fingerprint_preset()
    kwargs = {
        'persistent_context': True,
        'user_data_dir': str(profile_dir()),
        'os': 'windows',
        'humanize': 1.2,
        'locale': ['en-US', 'vi-VN'],
        'enable_cache': True,
        'headless': headless,
    }
    if preset:
        kwargs['fingerprint_preset'] = preset
    try:
        with Camoufox(**kwargs) as ctx:
            yield ctx
    except Exception as exc:
        raise RuntimeError(f'Không mở được trình duyệt Camoufox cho YouTube Studio: {exc}') from exc


def list_uploads(limit=200):
    with store.connect() as conn:
        rows = conn.execute(
            'SELECT id,source_hash,export_hash,project_id,scheduled_date,publish_hour,title,status,video_url,created '
            'FROM youtube_uploads ORDER BY scheduled_date DESC, created DESC LIMIT ?',
            (limit,),
        ).fetchall()
    return [
        {
            'id': r[0], 'source_hash': r[1], 'export_hash': r[2], 'project_id': r[3],
            'scheduled_date': r[4], 'publish_hour': r[5], 'title': r[6], 'status': r[7],
            'video_url': r[8], 'created': r[9],
        }
        for r in rows
    ]


def normalize_title(text):
    return re.sub(r'\s+', ' ', str(text or '')).strip().casefold()


def _strip_tags(text):
    return normalize_title(re.sub(r'#\S+', '', str(text or '')))


def check_duplicate(source_hash, export_hash, title=''):
    with store.connect() as conn:
        row = conn.execute(
            "SELECT scheduled_date,title,video_url FROM youtube_uploads "
            "WHERE (source_hash=? OR (export_hash!='' AND export_hash=?)) AND status IN ('scheduled','uploaded') LIMIT 1",
            (source_hash, export_hash),
        ).fetchone()
        if not row and title:
            want = _strip_tags(title)
            for r in conn.execute("SELECT scheduled_date,title,video_url FROM youtube_uploads WHERE status IN ('scheduled','uploaded')").fetchall():
                if want and _strip_tags(r[1]) == want:
                    row = r
                    break
    if row:
        raise ValueError(f'Video này đã được đăng/lên lịch lên YouTube (ngày {row[0]}: {row[1]}). Hệ thống chặn đăng trùng.')


def next_available_slot(start_date=None, today=None, extra_taken=None):
    base = today or datetime.now().date()
    if start_date:
        try:
            requested = date.fromisoformat(str(start_date))
            if requested > base:
                base = requested
        except ValueError as exc:
            raise ValueError('Ngày bắt đầu lịch đăng không hợp lệ (YYYY-MM-DD).') from exc
    with store.connect() as conn:
        taken = {
            r[0]
            for r in conn.execute(
                "SELECT scheduled_date FROM youtube_uploads WHERE status IN ('scheduled','uploaded')"
            ).fetchall()
        }
    if extra_taken:
        taken |= set(extra_taken)
    cursor = base
    while cursor.isoformat() in taken:
        cursor += timedelta(days=1)
    return cursor.isoformat()


def record_upload(project_id, source_hash, export_hash, scheduled_date, publish_hour, title, status='scheduled', video_url=''):
    uid = store.uid()
    created = store.now()
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO youtube_uploads (id,source_hash,export_hash,project_id,scheduled_date,publish_hour,title,status,video_url,created) '
            'VALUES (?,?,?,?,?,?,?,?,?,?)',
            (uid, source_hash, export_hash, project_id, scheduled_date, publish_hour, title, status, video_url, created),
        )
    return {
        'id': uid, 'source_hash': source_hash, 'export_hash': export_hash, 'project_id': project_id,
        'scheduled_date': scheduled_date, 'publish_hour': publish_hour, 'title': title,
        'status': status, 'video_url': video_url, 'created': created,
    }


def clear_project_upload(project_id):
    with store.connect() as conn:
        conn.execute('DELETE FROM youtube_uploads WHERE project_id=?', (project_id,))
    project = store.read(project_id)
    if 'youtube' in project:
        project.pop('youtube', None)
        store.save(project)
    return project


def open_login_session():
    """Launch Camoufox persistent profile so the user can sign into YouTube Studio once."""
    try:
        _ensure_camoufox_ready()
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    if not _BROWSER_LOCK.acquire(blocking=False):
        raise ValueError('Trình duyệt Camoufox YouTube Studio đang mở. Hãy đóng cửa sổ hiện tại trước khi mở lại.')

    def run():
        try:
            with _launch_persistent(headless=False) as ctx:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto('https://studio.youtube.com', wait_until='domcontentloaded', timeout=45_000)
                try:
                    page.wait_for_event('close', timeout=300_000)
                except Exception:
                    pass
        finally:
            _BROWSER_LOCK.release()

    threading.Thread(target=run, name='vietcut-yt-login', daemon=True).start()
    return {'ok': True, 'message': 'Đã mở cửa sổ Camoufox YouTube Studio. Hãy đăng nhập kênh của bạn rồi đóng cửa sổ trình duyệt.'}


def _format_studio_date(iso_date, sample=''):
    d = date.fromisoformat(iso_date)
    raw = str(sample or '').strip()
    if re.match(r'^\d{4}-\d{2}-\d{2}$', raw):
        return iso_date
    if re.search(r'\bthg\b', raw, re.I):
        return f'{d.day} thg {d.month}, {d.year}'
    if re.match(r'^\d{1,2}/\d{1,2}/\d{4}$', raw):
        return f'{d.day}/{d.month}/{d.year}'
    months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    return f'{months[d.month - 1]} {d.day}, {d.year}'


def _format_studio_time(hhmm, sample=''):
    hh, mm = [int(x) for x in str(hhmm or '19:00').split(':')[:2]]
    if re.search(r'\b(AM|PM)\b', str(sample or ''), re.I):
        ampm = 'PM' if hh >= 12 else 'AM'
        h12 = hh % 12 or 12
        return f'{h12}:{mm:02d} {ampm}'
    return f'{hh:02d}:{mm:02d}'


def _human_wait(page, min_ms=450, max_ms=1200, context=None):
    """Wait a randomized human-like duration while staying responsive to job cancellation."""
    remaining = max(0, int(random.uniform(min_ms, max_ms)))
    while remaining > 0:
        if context:
            context.check()
        step = min(250, remaining)
        page.wait_for_timeout(step)
        remaining -= step


def _human_idle_drift(page, context=None):
    """Move the pointer casually inside a safe viewport area after navigation."""
    from .media import Cancelled
    try:
        if context:
            context.check()
        vp = page.viewport_size or {'width': 1280, 'height': 720}
        x = random.randint(int(vp['width'] * 0.25), int(vp['width'] * 0.72))
        y = random.randint(int(vp['height'] * 0.2), int(vp['height'] * 0.65))
        # Camoufox native humanize=1.2 already interpolates each move; passing steps>1 multiplies maxTime per step.
        page.mouse.move(x, y)
        _human_wait(page, 180, 450, context)
    except Cancelled:
        raise
    except Exception:
        pass


def _human_move_and_click(page, locator, timeout=15_000, context=None):
    """Scroll into view, move pointer casually (Camoufox humanized cursor), and click with hang fallback."""
    from .media import Cancelled
    locator.wait_for(state='visible', timeout=timeout)
    try:
        locator.scroll_into_view_if_needed(timeout=min(timeout, 5000))
    except Exception:
        pass
    _human_wait(page, 140, 320, context)
    box = None
    try:
        box = locator.bounding_box()
        if box and box['width'] > 2 and box['height'] > 2:
            cx = box['x'] + box['width'] * random.uniform(0.35, 0.65)
            cy = box['y'] + box['height'] * random.uniform(0.35, 0.65)
            page.mouse.move(cx, cy)
    except Cancelled:
        raise
    except Exception:
        pass
    _human_wait(page, 110, 260, context)
    try:
        locator.click(delay=random.randint(45, 130), timeout=min(timeout, 8000))
        return
    except Cancelled:
        raise
    except Exception:
        pass
    # Camoufox humanize=1.2 can stall on Playwright hit-test clicks inside scrollable Studio containers.
    try:
        box = locator.bounding_box() or box
        if box and box['width'] > 2 and box['height'] > 2:
            cx = box['x'] + box['width'] * 0.5
            cy = box['y'] + box['height'] * 0.5
            page.mouse.click(cx, cy, delay=random.randint(45, 110))
            return
    except Cancelled:
        raise
    except Exception:
        pass
    locator.evaluate('el => el.click()')


def _human_scroll(page, container_selectors, context=None):
    """Scroll dialog content with mouse-wheel increments instead of instant JS scrollTop jumps."""
    scrolled = False
    for sel in container_selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                box = loc.bounding_box()
                if box and box['width'] > 20 and box['height'] > 20:
                    cx = box['x'] + box['width'] * random.uniform(0.35, 0.65)
                    cy = box['y'] + box['height'] * random.uniform(0.35, 0.65)
                    page.mouse.move(cx, cy)
                    for _ in range(random.randint(3, 5)):
                        page.mouse.wheel(0, random.randint(180, 320))
                        _human_wait(page, 130, 290, context)
                    scrolled = True
                    break
        except Exception:
            continue
    if not scrolled:
        try:
            for _ in range(3):
                page.mouse.wheel(0, random.randint(200, 340))
                _human_wait(page, 130, 260, context)
        except Exception:
            pass


def _human_type_text(page, text, context=None):
    """Type text character-by-character with natural variable keystroke cadence."""
    for idx, ch in enumerate(text):
        if context and idx % 10 == 0:
            context.check()
        if ch == '\n':
            page.keyboard.press('Enter')
            _human_wait(page, 120, 280, context)
            continue
        delay = random.randint(35, 92)
        page.keyboard.type(ch, delay=delay)
        if ch in (' ', ',', '.', '—', ':'):
            _human_wait(page, 40, 125, context)


def _human_type_input(page, locator, value, context=None):
    """Clear and type a short single-line input field like date or time."""
    _human_move_and_click(page, locator, timeout=8000, context=context)
    _human_wait(page, 120, 260, context)
    page.keyboard.press('Control+a')
    _human_wait(page, 90, 200, context)
    page.keyboard.press('Backspace')
    _human_wait(page, 140, 300, context)
    _human_type_text(page, value, context)
    _human_wait(page, 180, 360, context)
    page.keyboard.press('Enter')


def _read_editable(locator):
    return re.sub(r'\s+', ' ', locator.inner_text() or '').strip()


def _read_studio_state(page, include_tabs=True, context=None):
    scheduled_dates = set()
    titles = set()
    row_entries = []
    today_iso = datetime.now().date().isoformat()

    def scan_current():
        try:
            rows = page.locator('ytcp-video-row').all_inner_texts()
            for t in rows:
                is_draft = bool(re.search(r'\bDraft\b|Bản nháp', t, re.I))
                is_scheduled = bool(re.search(r'\bScheduled\b|Đã lên lịch|Lên lịch', t, re.I))
                is_published = bool(re.search(r'\bPublished\b|\bPublic\b|Công khai', t, re.I))
                row_dates = parse_studio_dates([t])
                if is_scheduled:
                    scheduled_dates.update(row_dates)
                elif is_published and today_iso in row_dates:
                    scheduled_dates.add(today_iso)
                lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
                row_title = ''
                for ln in lines:
                    if re.match(r'^\d+:\d+$', ln):
                        continue
                    row_title = ln
                    break
                norm = _strip_tags(row_title)
                row_entries.append({'text': t, 'title': norm, 'draft': is_draft, 'scheduled': is_scheduled, 'dates': row_dates})
                if norm and not is_draft and norm != 'final':
                    titles.add(norm)
        except Exception:
            pass

    if not include_tabs:
        scan_current()
        return scheduled_dates, titles, row_entries

    visited = False
    for tab_sel in (
        'tp-yt-paper-tab:has-text("Videos")',
        'tp-yt-paper-tab:has-text("Shorts")',
        'tp-yt-paper-tab:has-text("Video ngắn")',
    ):
        try:
            loc = page.locator(tab_sel).first
            if loc.count() and loc.is_visible():
                _human_move_and_click(page, loc, timeout=8000, context=context)
                _human_wait(page, 1300, 2200, context)
                scan_current()
                visited = True
        except Exception:
            continue
    if not visited:
        scan_current()
    return scheduled_dates, titles, row_entries


def _fill_editable(page, locator, text, context=None, chunked=False):
    """Focus a YouTube Studio contenteditable box and enter text with human-like pacing."""
    locator.wait_for(state='visible', timeout=45_000)
    want = re.sub(r'\s+', ' ', text).strip()
    if want and _read_editable(locator) == want:
        return True
    for _ in range(3):
        _human_move_and_click(page, locator, timeout=15_000, context=context)
        _human_wait(page, 140, 300, context)
        page.keyboard.press('Control+a')
        _human_wait(page, 100, 220, context)
        page.keyboard.press('Backspace')
        _human_wait(page, 200, 420, context)
        if not chunked or len(text) <= 140:
            _human_type_text(page, text, context)
        else:
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if context:
                    context.check()
                is_last_tags = i == len(lines) - 1 and line.strip().startswith('#')
                if is_last_tags:
                    _human_type_text(page, line, context)
                elif line:
                    page.keyboard.insert_text(line)
                if i < len(lines) - 1:
                    _human_wait(page, 110, 260, context)
                    page.keyboard.press('Enter')
                    _human_wait(page, 120, 280, context)
        _human_wait(page, 350, 750, context)
        current = _read_editable(locator)
        if current == want or (want and want[:20] in current):
            return True
    return False


def _schedule_button_status(page):
    """Return (has_schedule_label, is_enabled, button_text) for the visible Schedule/Save action button."""
    for sel in (
        'ytcp-uploads-dialog #done-button',
        '#done-button',
        'ytcp-video-visibility-edit-popup #save-button',
        '#save-button',
    ):
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                txt = re.sub(r'\s+', ' ', loc.inner_text() or '').strip()
                aria = re.sub(r'\s+', ' ', loc.get_attribute('aria-label') or '').strip()
                label = txt or aria
                is_sched = bool(re.search(r'\bSchedule\b|Lên lịch', label, re.I))
                disabled = bool(loc.is_disabled())
                return is_sched, not disabled, label
        except Exception:
            continue
    return False, False, ''


def _is_visibility_step_visible(page):
    for sel in (
        'ytcp-video-visibility-select',
        '#second-container-expand-button',
        '#datepicker-trigger',
        '#schedule-radio-button',
    ):
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return True
        except Exception:
            continue
    return False


def _advance_to_visibility(page, context=None):
    from .media import Cancelled
    for _ in range(8):
        if context:
            context.check()
        if _is_visibility_step_visible(page):
            _human_wait(page, 250, 500, context)
            return True
        next_btn = page.locator('#next-button').first
        try:
            next_btn.wait_for(state='visible', timeout=8000)
            wait_deadline = time.monotonic() + 12.0
            while next_btn.is_disabled() and time.monotonic() < wait_deadline:
                if context:
                    context.check()
                if _is_visibility_step_visible(page):
                    return True
                page.wait_for_timeout(400)
            if _is_visibility_step_visible(page):
                return True
            if next_btn.is_disabled():
                break
            _human_move_and_click(page, next_btn, timeout=8000, context=context)
            _human_wait(page, 850, 1550, context)
        except Cancelled:
            raise
        except Exception:
            if _is_visibility_step_visible(page):
                return True
            break
    # Fallback: click the Visibility stepper badge directly inside the upload wizard if present.
    for step_sel in (
        'ytcp-uploads-dialog #step-badge-3',
        'ytcp-uploads-dialog button[test-id="VISIBILITY"]',
        'ytcp-uploads-dialog [aria-label*="Visibility" i]',
        'ytcp-uploads-dialog [aria-label*="Chế độ hiển thị" i]',
    ):
        try:
            step_loc = page.locator(step_sel).first
            if step_loc.count() and step_loc.is_visible():
                _human_move_and_click(page, step_loc, timeout=6000, context=context)
                _human_wait(page, 600, 1100, context)
                if _is_visibility_step_visible(page):
                    return True
        except Cancelled:
            raise
        except Exception:
            continue
    return _is_visibility_step_visible(page)


def _normalize_time_key(text):
    cleaned = re.sub(r'[\s\u00a0\u202f]+', ' ', str(text or '')).strip().upper()
    m = re.match(r'^(\d{1,2}):(\d{2})(?:\s*(AM|PM))?$', cleaned)
    if not m:
        return ''
    hh = int(m.group(1))
    mm = int(m.group(2))
    ampm = m.group(3)
    if ampm == 'PM' and hh < 12:
        hh += 12
    elif ampm == 'AM' and hh == 12:
        hh = 0
    return f'{hh:02d}:{mm:02d}'


def _ensure_schedule_expanded(page, context=None):
    from .media import Cancelled
    date_trigger = page.locator('#datepicker-trigger').first
    sched_radio = page.locator('#schedule-radio-button, tp-yt-paper-radio-button[name="SCHEDULE"]').first
    for _ in range(3):
        if context:
            context.check()
        date_vis = False
        try:
            date_vis = bool(date_trigger.count() and date_trigger.is_visible())
        except Exception:
            date_vis = False
        radio_ok = True
        try:
            if sched_radio.count() and sched_radio.is_visible():
                checked = sched_radio.get_attribute('aria-checked')
                has_attr = sched_radio.get_attribute('checked') is not None
                radio_ok = checked == 'true' or has_attr
                if not radio_ok:
                    _human_move_and_click(page, sched_radio, timeout=6000, context=context)
                    _human_wait(page, 450, 850, context)
                    date_vis = bool(date_trigger.count() and date_trigger.is_visible())
        except Cancelled:
            raise
        except Exception:
            pass
        if date_vis and radio_ok:
            return True
        for selector in (
            '#second-container-expand-button',
            '#schedule-radio-button',
            'tp-yt-paper-radio-button[name="SCHEDULE"]',
            '#second-container #visibility-title',
            '#second-container',
        ):
            try:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible():
                    _human_move_and_click(page, loc, timeout=7000, context=context)
                    for _ in range(6):
                        if context:
                            context.check()
                        if date_trigger.count() and date_trigger.is_visible():
                            return True
                        page.wait_for_timeout(350)
            except Cancelled:
                raise
            except Exception:
                continue
        _human_scroll(
            page,
            ['ytcp-uploads-dialog #scrollable-content', 'ytcp-video-visibility-edit-popup #scrollable-content', 'ytcp-video-visibility-select'],
            context=context,
        )
    try:
        return bool(date_trigger.count() and date_trigger.is_visible())
    except Exception:
        return False


def _fill_schedule_fields(page, scheduled_date, publish_hour, context=None):
    from .media import Cancelled
    try:
        page.locator('ytcp-video-visibility-select, #second-container-expand-button, #datepicker-trigger').first.wait_for(
            state='visible', timeout=8000
        )
    except Cancelled:
        raise
    except Exception:
        pass

    _human_scroll(
        page,
        ['ytcp-uploads-dialog #scrollable-content', 'ytcp-uploads-dialog tp-yt-iron-pages', 'ytcp-video-visibility-edit-popup #scrollable-content', 'ytcp-video-visibility-select'],
        context=context,
    )
    _human_wait(page, 250, 550, context)

    schedule_selected = _ensure_schedule_expanded(page, context=context)

    date_trigger = page.locator('#datepicker-trigger').first
    date_ok = False
    for _ in range(2):
        if not schedule_selected:
            break
        try:
            if date_trigger.count() and date_trigger.is_visible():
                _human_move_and_click(page, date_trigger, timeout=7000, context=context)
                _human_wait(page, 350, 700, context)
                dp_input = page.locator('ytcp-date-picker input').first
                dp_input.wait_for(state='visible', timeout=6000)
                existing = dp_input.input_value()
                date_str = _format_studio_date(scheduled_date, existing)
                _human_type_input(page, dp_input, date_str, context=context)
                _human_wait(page, 450, 850, context)
                if dp_input.is_visible():
                    page.keyboard.press('Enter')
                    _human_wait(page, 300, 600, context)
                if dp_input.is_visible():
                    page.keyboard.press('Escape')
                    _human_wait(page, 250, 450, context)
                trigger_dates = parse_studio_dates([date_trigger.inner_text() or ''])
                if scheduled_date in trigger_dates:
                    date_ok = True
                    break
        except Cancelled:
            raise
        except Exception:
            continue

    time_ok = False
    want_time_key = _normalize_time_key(publish_hour)
    time_input = page.locator('#time-of-day-container input, ytcp-form-input-container input[aria-label*="time" i], ytcp-form-input-container input[aria-label*="giờ" i]').first
    for _ in range(2):
        if not schedule_selected:
            break
        try:
            if time_input.count() and time_input.is_visible():
                existing_time = time_input.input_value()
                if not existing_time:
                    try:
                        if str(page.locator('html').get_attribute('lang') or '').lower().startswith('en'):
                            existing_time = '12:00 AM'
                    except Exception:
                        pass
                time_str = _format_studio_time(publish_hour, existing_time)
                _human_type_input(page, time_input, time_str, context=context)
                _human_wait(page, 350, 700, context)
                cur_key = _normalize_time_key(time_input.input_value())
                if want_time_key and cur_key == want_time_key:
                    time_ok = True
                    break
                # Try picking from open time dropdown if typing did not commit.
                menu_items = page.locator('tp-yt-paper-listbox tp-yt-paper-item')
                for idx in range(menu_items.count()):
                    item = menu_items.nth(idx)
                    try:
                        if _normalize_time_key(item.inner_text()) == want_time_key:
                            _human_move_and_click(page, item, timeout=4000, context=context)
                            _human_wait(page, 300, 600, context)
                            break
                    except Cancelled:
                        raise
                    except Exception:
                        continue
                cur_key = _normalize_time_key(time_input.input_value())
                if want_time_key and cur_key == want_time_key:
                    time_ok = True
                    break
        except Cancelled:
            raise
        except Exception:
            continue

    # Scroll action button into view so the Schedule button is immediately visible to the user.
    for btn_sel in ('ytcp-uploads-dialog #done-button', '#done-button', 'ytcp-video-visibility-edit-popup #save-button', '#save-button'):
        try:
            btn = page.locator(btn_sel).first
            if btn.count() and btn.is_visible():
                btn.scroll_into_view_if_needed(timeout=3000)
                break
        except Exception:
            continue

    btn_ready, btn_enabled, btn_text = _schedule_button_status(page)
    return {
        'schedule_selected': schedule_selected,
        'date_ok': date_ok,
        'time_ok': time_ok,
        'button_ready': btn_ready,
        'button_enabled': btn_enabled,
        'button_text': btn_text,
    }


def _extract_video_id(url):
    text = str(url or '')
    for pat in (
        r'youtu\.be/([A-Za-z0-9_-]{6,})',
        r'[?&]v=([A-Za-z0-9_-]{6,})',
        r'/shorts/([A-Za-z0-9_-]{6,})',
        r'/video/([A-Za-z0-9_-]{6,})',
    ):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    return ''


def _is_upload_complete_text(text):
    """Return True when YouTube Studio upload progress indicates 100% file upload completion."""
    raw = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not raw:
        return False
    if re.search(r'(?:uploading|đang tải lên)\s*\b([0-9]|[1-9][0-9])%', raw, re.I):
        return False
    if re.search(r'\b([0-9]|[1-9][0-9])%\s*(?:uploaded|đã tải lên|left|còn lại)', raw, re.I):
        return False
    return bool(re.search(
        r'\b100%|upload complete|uploaded\s+100%|checks?\s+complete|checking\b|no issues found|processing\b|finished processing|'
        r'đã tải lên\s*100%|tải lên đã hoàn tất|quá trình tải lên|đang kiểm tra|kiểm tra đã hoàn tất|không tìm thấy vấn đề|đang xử lý|đã xử lý',
        raw,
        re.I,
    ))


def _read_draft_link(page):
    try:
        link = page.locator('ytcp-uploads-dialog a[href*="youtu.be/"], ytcp-uploads-dialog a[href*="youtube.com/watch"], ytcp-uploads-dialog a[href*="youtube.com/shorts/"], a[href*="youtu.be/"], a[href*="youtube.com/watch"]').first
        if link.count():
            href = link.get_attribute('href') or ''
            return href, _extract_video_id(href)
    except Exception:
        pass
    return '', ''


def _wait_for_upload_complete(page, context=None, timeout_seconds=1800):
    """Wait in headless mode until YouTube Studio finishes uploading 100% of the video file."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if context:
            context.check()
        if page.is_closed():
            raise RuntimeError('Trình duyệt ẩn YouTube Studio đã đóng khi đang tải video lên.')
        texts = []
        for sel in (
            'ytcp-video-upload-progress',
            'ytcp-uploads-dialog .progress-label',
            'ytcp-uploads-dialog [class*="progress"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count():
                    txt = re.sub(r'\s+', ' ', loc.inner_text() or '').strip()
                    if txt:
                        texts.append(txt)
            except Exception:
                continue
        combined = ' | '.join(texts)
        if _is_upload_complete_text(combined):
            return combined
        if context and combined:
            pct = re.search(r'(\d{1,3})%', combined)
            if pct:
                context.progress(92, f'Đang tải video ẩn lên YouTube Studio ({pct.group(1)}%)...')
        page.wait_for_timeout(1000)
    raise TimeoutError('Hết thời gian chờ tải video lên YouTube Studio ở chế độ ẩn.')


def _open_studio_and_prepare(page, title, start_date, context=None):
    page.goto('https://studio.youtube.com', wait_until='domcontentloaded', timeout=45_000)
    _human_wait(page, 1300, 2400, context)
    _human_idle_drift(page, context)
    if 'accounts.google.com' in page.url:
        raise RuntimeError('Chưa đăng nhập YouTube Studio. Hãy bấm "Đăng nhập YouTube Studio" trước.')
    create_btn = page.locator('#create-icon, ytcp-button#create-icon, [aria-label*="Create" i], [aria-label*="Tạo" i]').first
    create_btn.wait_for(state='visible', timeout=25_000)

    if context:
        context.progress(86, 'Đang kiểm tra lịch trống và video trùng trên kênh YouTube Studio...')
    studio_taken = set()
    studio_titles = set()
    try:
        content_nav = page.locator('#menu-item-1, a[href*="/videos"]').first
        if content_nav.count() and content_nav.is_visible():
            _human_move_and_click(page, content_nav, timeout=10_000, context=context)
            _human_wait(page, 1400, 2400, context)
        studio_taken, studio_titles, _ = _read_studio_state(page, include_tabs=True, context=context)
    except Exception:
        pass

    if _strip_tags(title) and _strip_tags(title) in studio_titles:
        raise ValueError(f'Video "{title}" đã có sẵn trên kênh YouTube Studio. Hệ thống chặn đăng trùng.')

    return create_btn, next_available_slot(start_date, extra_taken=studio_taken)


def _upload_and_fill_details(page, create_btn, mp4_path, title, description, scheduled_date, publish_hour, context=None):
    if context:
        context.progress(88, 'Đang mở hộp tải video lên YouTube Studio...')
    _human_move_and_click(page, create_btn, timeout=15_000, context=context)
    _human_wait(page, 450, 950, context)
    upload_item = page.locator('#text-item-0, tp-yt-paper-item:has-text("Upload"), tp-yt-paper-item:has-text("Tải video")').first
    _human_move_and_click(page, upload_item, timeout=15_000, context=context)
    _human_wait(page, 500, 1000, context)
    file_input = page.locator('input[type="file"]').first
    file_input.set_input_files(str(Path(mp4_path).resolve()))
    if context:
        context.progress(90, f'Đang tải video và nhập liệu tự nhiên cho lịch {scheduled_date} {publish_hour}')

    title_box = page.locator('ytcp-video-title #textbox').first
    title_box.wait_for(state='visible', timeout=45_000)
    # Wait for YouTube Studio to hydrate initial filename ("final") and upload defaults before overwriting.
    _human_wait(page, 2100, 3200, context)
    _fill_editable(page, title_box, title[:100], context=context, chunked=False)
    _human_wait(page, 550, 1150, context)
    desc_box = page.locator('ytcp-video-description #textbox').first
    if desc_box.count():
        _fill_editable(page, desc_box, description[:5000], context=context, chunked=True)
        _human_wait(page, 550, 1100, context)
    not_kids = page.locator('tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]').first
    if not_kids.count():
        _human_scroll(
            page,
            ['ytcp-uploads-dialog #scrollable-content', 'ytcp-uploads-dialog tp-yt-iron-pages'],
            context=context,
        )
        _human_move_and_click(page, not_kids, timeout=10_000, context=context)
        _human_wait(page, 450, 950, context)

    # Re-verify title only if YouTube Studio's late hydration overwrote it.
    expected_title = re.sub(r'\s+', ' ', title[:100]).strip()
    current_title = _read_editable(title_box)
    if current_title != expected_title and expected_title[:20] not in current_title:
        _fill_editable(page, title_box, title[:100], context=context, chunked=False)
        _human_wait(page, 400, 800, context)

    draft_url, draft_id = _read_draft_link(page)
    _advance_to_visibility(page, context=context)
    _fill_schedule_fields(page, scheduled_date, publish_hour, context=context)
    if not draft_id:
        draft_url, draft_id = _read_draft_link(page)
    return draft_url, draft_id


def _wait_content_rows(page, context=None, timeout_seconds=6.0):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if context:
            context.check()
        try:
            rows = page.locator('ytcp-video-row')
            if rows.count() > 0:
                return rows.count()
            empty = page.locator('ytcp-empty-state, [class*="empty-state"]').first
            if empty.count() and empty.is_visible():
                return 0
        except Exception:
            pass
        page.wait_for_timeout(350)
    try:
        return page.locator('ytcp-video-row').count()
    except Exception:
        return 0


def _open_draft_for_schedule(page, draft_id, title, scheduled_date, publish_hour, context=None, draft_url=''):
    """Open the already-uploaded Draft in visible YouTube Studio and ready the Schedule screen."""
    from .media import Cancelled
    page.goto('https://studio.youtube.com', wait_until='domcontentloaded', timeout=45_000)
    _human_wait(page, 1200, 2000, context)
    if 'accounts.google.com' in page.url:
        raise RuntimeError('Chưa đăng nhập YouTube Studio. Hãy bấm "Đăng nhập YouTube Studio" trước.')

    opened_modal = False
    opened_vis_popup = False
    try:
        content_nav = page.locator('#menu-item-1, a[href*="/videos"]').first
        content_nav.wait_for(state='visible', timeout=15_000)
        _human_move_and_click(page, content_nav, timeout=10_000, context=context)
        _wait_content_rows(page, context=context, timeout_seconds=6.0)
        want_title = _strip_tags(title)
        is_short = '#shorts' in str(title or '').lower() or '/shorts/' in str(draft_url or '').lower()
        tab_selectors = (
            (
                'tp-yt-paper-tab:has-text("Shorts")',
                'tp-yt-paper-tab:has-text("Video ngắn")',
                'tp-yt-paper-tab:has-text("Videos")',
            )
            if is_short
            else (
                'tp-yt-paper-tab:has-text("Videos")',
                'tp-yt-paper-tab:has-text("Shorts")',
                'tp-yt-paper-tab:has-text("Video ngắn")',
            )
        )
        matched_row = None
        for tab_sel in (None, *tab_selectors):
            if tab_sel is not None:
                tab = page.locator(tab_sel).first
                if not (tab.count() and tab.is_visible()):
                    continue
                _human_move_and_click(page, tab, timeout=8000, context=context)
                _human_wait(page, 700, 1200, context)
                _wait_content_rows(page, context=context, timeout_seconds=6.0)
            rows = page.locator('ytcp-video-row')
            row_count = rows.count()
            for idx in range(row_count):
                row = rows.nth(idx)
                try:
                    row_text = row.inner_text()
                except Exception:
                    continue
                has_id = bool(draft_id and row.locator(f'a[href*="{draft_id}"]').count())
                norm_row = _strip_tags(row_text)
                is_draft_row = bool(re.search(r'\bDraft\b|Bản nháp', row_text, re.I))
                has_title = bool(
                    want_title
                    and is_draft_row
                    and (want_title in norm_row or (len(want_title) > 24 and want_title[:24] in norm_row))
                )
                if not (has_id or has_title):
                    continue
                matched_row = row
                try:
                    row.scroll_into_view_if_needed(timeout=4000)
                    box = row.bounding_box()
                    if box and box['width'] > 20 and box['height'] > 10:
                        page.mouse.move(box['x'] + box['width'] * 0.35, box['y'] + box['height'] * 0.5)
                        _human_wait(page, 250, 450, context)
                except Cancelled:
                    raise
                except Exception:
                    pass
                for btn_sel in (
                    'ytcp-button:has-text("Edit draft")',
                    'button:has-text("Edit draft")',
                    '[aria-label*="Edit draft" i]',
                    'ytcp-button:has-text("Chỉnh sửa bản nháp")',
                    'button:has-text("Chỉnh sửa bản nháp")',
                    '[aria-label*="Chỉnh sửa bản nháp" i]',
                    '#edit-draft-button',
                ):
                    btn = row.locator(btn_sel).first
                    if btn.count() and btn.is_visible():
                        _human_move_and_click(page, btn, timeout=8000, context=context)
                        dialog = page.locator('ytcp-uploads-dialog').first
                        dialog.wait_for(state='visible', timeout=15_000)
                        opened_modal = True
                        break
                if opened_modal:
                    break
                # Fallback inside Content row: click visibility cell trigger to open Schedule popup directly.
                vis_cell = row.locator('.tablecell-visibility').first
                if vis_cell.count() and vis_cell.is_visible():
                    trig = vis_cell.locator('ytcp-icon-button, ytcp-dropdown-trigger, .edit-icon, [role="button"], #visibility-text, .icon-text-edit-triangle-wrap').first
                    target = trig if trig.count() else vis_cell
                    _human_move_and_click(page, target, timeout=8000, context=context)
                    page.locator('ytcp-video-visibility-select').first.wait_for(state='visible', timeout=10_000)
                    opened_vis_popup = True
                    break
            if opened_modal or opened_vis_popup:
                break
    except Cancelled:
        raise
    except Exception:
        opened_modal = False
        opened_vis_popup = False

    if opened_modal:
        _human_wait(page, 700, 1200, context)
        _advance_to_visibility(page, context=context)
        _fill_schedule_fields(page, scheduled_date, publish_hour, context=context)
        return True

    if opened_vis_popup:
        _human_wait(page, 500, 900, context)
        _fill_schedule_fields(page, scheduled_date, publish_hour, context=context)
        return False

    if draft_id:
        page.goto(f'https://studio.youtube.com/video/{draft_id}/edit', wait_until='domcontentloaded', timeout=45_000)
        try:
            page.locator('ytcp-video-title, #visibility-container').first.wait_for(state='visible', timeout=15_000)
        except Exception:
            pass
        _human_wait(page, 700, 1200, context)
        vis_btn = page.locator('#visibility-container, ytcp-video-metadata-visibility, [aria-label*="Visibility" i], [aria-label*="Chế độ hiển thị" i]').first
        if vis_btn.count() and vis_btn.is_visible():
            _human_move_and_click(page, vis_btn, timeout=10_000, context=context)
            _human_wait(page, 600, 1100, context)
            _fill_schedule_fields(page, scheduled_date, publish_hour, context=context)
        return False

    raise RuntimeError('Không mở lại được bản nháp video vừa tải lên YouTube Studio. Hãy tắt chế độ headless để kiểm tra trực tiếp.')


def _wait_for_user_schedule(page, title, scheduled_date, draft_url='', context=None, modal_mode=True, draft_id=''):
    from .media import Cancelled

    closed = False
    confirmed = False
    video_url = draft_url
    final_date = scheduled_date
    saw_dialog = modal_mode
    saw_vis_popup = False
    for _ in range(600):
        if context:
            context.check()
        if page.is_closed():
            closed = True
            break
        try:
            upload_dialog = page.locator('ytcp-uploads-dialog').first
            if upload_dialog.count() and upload_dialog.is_visible():
                saw_dialog = True
            vis_popup = page.locator('ytcp-video-visibility-edit-popup').first
            if vis_popup.count() and vis_popup.is_visible():
                saw_vis_popup = True
            share_dialog = page.locator('ytcp-video-share-dialog, #share-url').first
            if share_dialog.count() and share_dialog.is_visible():
                confirmed = True
                try:
                    parsed = parse_studio_dates([share_dialog.inner_text()])
                    if parsed:
                        final_date = sorted(parsed)[0]
                except Exception:
                    pass
                link = page.locator('a[href*="youtu.be/"], a[href*="youtube.com/watch"], a[href*="youtube.com/shorts/"]').first
                if link.count():
                    video_url = link.get_attribute('href') or video_url
                break
            if not modal_mode:
                vis_box = page.locator('#visibility-container, ytcp-video-metadata-visibility').first
                save_btn = page.locator('#save').first
                if vis_box.count() and vis_box.is_visible():
                    vis_text = vis_box.inner_text() or ''
                    save_disabled = save_btn.count() and save_btn.is_disabled()
                    if save_disabled and re.search(r'\bScheduled\b|Đã lên lịch|Lên lịch', vis_text, re.I):
                        confirmed = True
                        parsed = parse_studio_dates([vis_text])
                        if parsed:
                            final_date = sorted(parsed)[0]
                        break
                if saw_vis_popup and (not vis_popup.count() or not vis_popup.is_visible()):
                    _human_wait(page, 1200, 1800, context)
                    _, _, rows = _read_studio_state(page, include_tabs=False, context=context)
                    want = _strip_tags(title)
                    matched = [r for r in rows if (want and (want in r['title'] or (len(want) > 24 and want[:24] in r['title'])))]
                    if matched and any(r['scheduled'] for r in matched):
                        confirmed = True
                        sched = next(r for r in matched if r['scheduled'])
                        if sched['dates']:
                            final_date = sorted(sched['dates'])[0]
                        break
                    saw_vis_popup = False
            if saw_dialog and (not upload_dialog.count() or not upload_dialog.is_visible()):
                # Dialog closed: verify in Content list that video is genuinely Scheduled, NOT Draft.
                _human_wait(page, 1400, 2000, context)
                _, _, rows = _read_studio_state(page, include_tabs=True, context=context)
                want = _strip_tags(title)
                matched = [r for r in rows if want and (want in r['title'] or (len(want) > 24 and want[:24] in r['title']))]
                if matched and any(r['scheduled'] for r in matched):
                    confirmed = True
                    sched = next(r for r in matched if r['scheduled'])
                    if sched['dates']:
                        final_date = sorted(sched['dates'])[0]
                else:
                    raise Cancelled('Video mới chỉ được lưu ở trạng thái Nháp (Draft), chưa bấm Lên lịch.')
                break
        except Cancelled:
            raise
        except Exception:
            pass
        page.wait_for_timeout(1000)
    if confirmed:
        return {'video_url': video_url, 'scheduled_date': final_date}
    if closed:
        raise Cancelled('Bạn đã đóng YouTube Studio trước khi bấm Lên lịch.')
    raise TimeoutError('Hết thời gian chờ bạn bấm nút Lên lịch trên YouTube Studio.')


def _report_ready_progress(page, scheduled_date, publish_hour, context=None, prefix=''):
    if not context:
        return
    btn_ready, _, _ = _schedule_button_status(page)
    dp = page.locator('#datepicker-trigger').first
    has_date = False
    try:
        if dp.count() and dp.is_visible():
            has_date = scheduled_date in parse_studio_dates([dp.inner_text() or ''])
    except Exception:
        has_date = False
    if btn_ready and has_date:
        context.progress(95, f'{prefix}Đã chọn sẵn Lên lịch ({scheduled_date} {publish_hour}) và nút Lên lịch. Hãy kiểm tra và tự bấm nút Lên lịch (Schedule).')
    elif btn_ready:
        context.progress(95, f'{prefix}Đã bật nút Lên lịch ({scheduled_date} {publish_hour}). Hãy kiểm tra ngày/giờ rồi bấm nút Lên lịch (Schedule).')
    else:
        context.progress(95, f'{prefix}Đã mở YouTube Studio nhưng chưa tự chọn hết mục Lên lịch ({scheduled_date} {publish_hour}). Cửa sổ vẫn đang mở để bạn chọn Lên lịch và bấm xác nhận.')


def upload_and_schedule(mp4_path, title, description, scheduled_date, publish_hour='19:00', context=None, start_date=None, headless=True):
    if UPLOAD_HOOK is not None:
        return UPLOAD_HOOK(
            mp4_path=mp4_path, title=title, description=description,
            scheduled_date=scheduled_date, publish_hour=publish_hour, context=context, headless=headless,
        )

    _ensure_camoufox_ready()
    if not _BROWSER_LOCK.acquire(blocking=False):
        raise RuntimeError('Trình duyệt Camoufox YouTube Studio đang mở. Hãy đóng cửa sổ đang mở rồi thử lại.')

    try:
        if headless:
            if context:
                context.progress(85, 'Đang mở YouTube Studio chạy ẩn (headless) để kiểm tra lịch và tải video...')
            draft_url = ''
            draft_id = ''
            with _launch_persistent(headless=True) as browser:
                page = browser.pages[0] if browser.pages else browser.new_page()
                create_btn, scheduled_date = _open_studio_and_prepare(page, title, start_date, context=context)
                draft_url, draft_id = _upload_and_fill_details(
                    page, create_btn, mp4_path, title, description, scheduled_date, publish_hour, context=context,
                )
                _wait_for_upload_complete(page, context=context)
                if not draft_id:
                    draft_url, draft_id = _read_draft_link(page)
                # Give Studio a moment to finish saving draft metadata before closing headless session.
                _human_wait(page, 900, 1500, context)

            if context:
                context.progress(94, 'Đã tải xong ở chế độ ẩn. Đang mở cửa sổ YouTube Studio để bạn bấm Lên lịch...')
            with _launch_persistent(headless=False) as browser:
                page = browser.pages[0] if browser.pages else browser.new_page()
                modal_mode = _open_draft_for_schedule(page, draft_id, title, scheduled_date, publish_hour, context=context, draft_url=draft_url)
                _report_ready_progress(page, scheduled_date, publish_hour, context=context)
                return _wait_for_user_schedule(page, title, scheduled_date, draft_url=draft_url, context=context, modal_mode=modal_mode, draft_id=draft_id)

        if context:
            context.progress(85, 'Đang mở Camoufox YouTube Studio kiểm tra lịch và video trùng...')
        with _launch_persistent(headless=False) as browser:
            page = browser.pages[0] if browser.pages else browser.new_page()
            create_btn, scheduled_date = _open_studio_and_prepare(page, title, start_date, context=context)
            draft_url, draft_id = _upload_and_fill_details(
                page, create_btn, mp4_path, title, description, scheduled_date, publish_hour, context=context,
            )
            # Never auto-click #done-button: let the user inspect and click Schedule themselves.
            _report_ready_progress(page, scheduled_date, publish_hour, context=context)
            return _wait_for_user_schedule(page, title, scheduled_date, draft_url=draft_url, context=context, modal_mode=True, draft_id=draft_id)
    finally:
        _BROWSER_LOCK.release()
