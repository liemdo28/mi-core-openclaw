"""RAW Content Engine — một mã việc, một trạng thái, một nhật ký (OpenClaw).

Mã việc: RAW-20261112. Kế thừa chiến dịch cũ của Jarvis (chỉ đọc, không sửa DB cũ).
Quy tắc cứng:
  - Không bao giờ đăng production (publish_allowed luôn = 0, không có lệnh bật).
  - Mỗi ngày (giờ VN) tối đa MỘT đầu ra; mỗi (bài, phiên bản) chỉ một lần (khoá duy nhất).
  - Đang tạm dừng -> lượt chạy bỏ qua, chỉ ghi nhật ký.
  - Có bản đang chờ duyệt -> không làm bài kế tiếp.
  - Chưa có hướng từ chủ chiến dịch -> không làm gì.
  - Lỗi không tự chạy lại; chủ chiến dịch dùng `thu-lai`.

CLI:  raw_job.py init|status|tick|render|mcp
      raw_job.py pause|resume [--by X]
      raw_job.py direction "<hướng>" | approve N | reject N "<lý do>" | retry N
"""
import argparse, contextlib, hashlib, html, json, os, re, sqlite3, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

if __package__:
    from . import mcp_protocol
else:
    import mcp_protocol

JOB = 'RAW-20261112'
VN = timezone(timedelta(hours=7))
HOME = Path(os.path.expanduser('~'))
LOCAL = Path(os.environ.get('LOCALAPPDATA', HOME / 'AppData/Local'))
STATE = Path(os.environ.get('RAW_STATE', LOCAL / 'OpenClaw/mi-private-state/raw'))
LEGACY = Path(os.environ.get('MI_LEGACY_ROOT', LOCAL / 'Mi/Jarvis/.mi-local'))
LEGACY_DB = LEGACY / 'unified/data/raw-content-schedule.sqlite'
LEGACY_GOALS = LEGACY / 'workspace/website-goals'
OPENCLAW_CFG = HOME / '.openclaw/openclaw.json'
OPENCLAW_URL = os.environ.get('OPENCLAW_URL', 'http://127.0.0.1:18789')
NODE = LOCAL / 'OpenClaw/cli/node.exe'
OPENCLAW_MJS = LOCAL / 'OpenClaw/cli/node_modules/openclaw/openclaw.mjs'
IMAGE_MODEL = os.environ.get('RAW_IMAGE_MODEL', 'openai/gpt-image-2')
FAKE = os.environ.get('RAW_FAKE_PROVIDERS') == '1'   # chỉ dùng cho kiểm thử tổng hợp
CADENCE_DAYS = 3
RUN_HOUR = 9
STALE_DRAFTING = 2 * 3600
DEFAULT_STATE = LOCAL / 'OpenClaw/mi-private-state/raw'
DEFAULT_EXPORT = HOME / '.openclaw/workspace/raw'


def state_key(state):
    return hashlib.sha256(os.path.normcase(str(Path(state).resolve())).encode('utf-8')).hexdigest()[:16]


IS_PROD = STATE.resolve() == DEFAULT_STATE.resolve()
SANDBOX_LABEL = '[SANDBOX — BẢN THỬ, KHÔNG PHẢI RAW THẬT]'
# Bản cho điện thoại: đặt trong workspace của Mi để Mi gửi kèm được (MEDIA:). Bản thử để riêng.
EXPORT = Path(os.environ.get('RAW_EXPORT') or (DEFAULT_EXPORT if IS_PROD else DEFAULT_EXPORT / '_thu' / state_key(STATE)))
# Tin báo khi có bản nháp: kênh:mã người nhận (chỉ chủ). Bản thử mặc định không gửi.
NOTIFY = os.environ.get('RAW_NOTIFY', '')
# Khoá phiên Gateway tách theo môi trường: bản thử không bao giờ dùng chung ngữ cảnh với việc thật.
ENV = 'prod' if IS_PROD else 'sandbox-' + state_key(STATE)


def validate_environment():
    """Check configured paths before side effects, not against concurrent local races."""
    global IS_PROD, ENV

    def directory(value):
        path = Path(value)
        if not path.is_absolute():
            raise ValueError('Project directories must be absolute')
        try:
            canonical = path.resolve()
            if canonical != path or (path.exists() and not path.is_dir()):
                raise ValueError('Project directories must not contain links or non-directory paths')
        except (OSError, RuntimeError):
            raise ValueError('Project directory cannot be validated') from None
        return canonical

    state, export = directory(STATE), directory(EXPORT)
    production_state = DEFAULT_STATE.resolve()
    production_export = DEFAULT_EXPORT.resolve()
    is_production = state == production_state
    if FAKE and is_production:
        raise ValueError('Synthetic providers require a separate project state directory')
    if not is_production:
        reserved = production_export / '_thu' / state_key(state)
        if (production_export.is_relative_to(export)
                or (export.is_relative_to(production_export) and not export.is_relative_to(reserved))):
            raise ValueError('Sandbox export overlaps another project export namespace')
    IS_PROD = is_production
    ENV = 'prod' if is_production else 'sandbox-' + state_key(state)
    return {'production': is_production, 'environment': ENV}

LABEL = {'done_legacy': 'Xong (Jarvis cũ)', 'needs_direction': 'Chờ người phụ trách chốt hướng', 'pending': 'Chờ đến hạn',
         'drafting': 'Đang làm', 'awaiting_review': 'Chờ người phụ trách duyệt', 'approved': 'Đã duyệt (chưa đăng)',
         'rejected': 'Bị từ chối — sẽ làm lại', 'qa_failed': 'QA trượt — không duyệt được, chủ chiến dịch từ chối để làm lại', 'failed': 'Lỗi — cần chủ chiến dịch cho thử lại'}


def now(): return time.time()
def vn(ts): return datetime.fromtimestamp(ts, VN).strftime('%d/%m/%Y %H:%M') if ts else '—'
def vn_day(ts): return datetime.fromtimestamp(ts, VN).strftime('%Y-%m-%d')
def sha(raw): return hashlib.sha256(raw).hexdigest()


def db():
    validate_environment()
    STATE.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(STATE / 'raw-job.sqlite', timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY, title TEXT, paused INT DEFAULT 0, direction TEXT,
        direction_at REAL, publish_allowed INT DEFAULT 0 CHECK(publish_allowed=0), facts TEXT, facts_sha TEXT,
        facts_source TEXT, created REAL);
    CREATE TABLE IF NOT EXISTS posts(post INT PRIMARY KEY, angle TEXT, working_title TEXT, due REAL, status TEXT,
        revision INT DEFAULT 0, legacy_task TEXT, folder TEXT, feedback TEXT, error TEXT, lease REAL, updated REAL);
    CREATE TABLE IF NOT EXISTS outputs(id INTEGER PRIMARY KEY, post INT, revision INT, period_key TEXT UNIQUE,
        day TEXT, created REAL, folder TEXT, qa_passed INT, status TEXT);
    CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY, at REAL, actor TEXT, channel TEXT, kind TEXT,
        post INT, detail TEXT);''')
    c.execute('''UPDATE posts SET status='qa_failed' WHERE status IN ('awaiting_review','approved') AND EXISTS(SELECT 1 FROM outputs o
        WHERE o.post=posts.post AND o.revision=posts.revision AND COALESCE(o.qa_passed,0)=0)''')
    c.execute("UPDATE outputs SET status='qa_failed' WHERE status IN ('awaiting_review','approved') AND COALESCE(qa_passed,0)=0")
    c.commit()
    return c


def log(c, kind, detail='', post=None, actor='mi', channel='system'):
    c.execute('INSERT INTO activity(at,actor,channel,kind,post,detail) VALUES(?,?,?,?,?,?)',
              (now(), actor, channel, kind, post, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)))


@contextlib.contextmanager
def tx():
    c = db()
    try:
        c.execute('BEGIN IMMEDIATE'); yield c; c.commit()
    except BaseException:
        c.rollback(); raise
    finally:
        c.close()


def job(c):
    row = c.execute('SELECT * FROM job WHERE id=?', (JOB,)).fetchone()
    if not row: raise SystemExit('Chưa khởi tạo. Chạy: raw_job.py init')
    return row


# ---------------------------------------------------------------- khởi tạo từ Jarvis cũ (chỉ đọc)
def init():
    with tx() as c:
        if c.execute('SELECT 1 FROM job WHERE id=?', (JOB,)).fetchone():
            return {'job': JOB, 'note': 'đã khởi tạo trước đó — giữ nguyên'}
        legacy = sqlite3.connect(LEGACY_DB.resolve().as_uri() + '?mode=ro', uri=True); legacy.row_factory = sqlite3.Row
        rows = legacy.execute('SELECT post,status,task_id,preview_url,error FROM posts ORDER BY post').fetchall()
        legacy.close()
        facts = None; facts_source = None
        for r in reversed(rows):
            p = LEGACY_GOALS / str(r['task_id'] or '') / 'receipt.json'
            if r['task_id'] and p.exists():
                rec = json.loads(p.read_text(encoding='utf-8'))
                if rec.get('facts'):
                    facts = rec['facts']; facts_source = {'receipt': str(p), 'receipt_sha256': sha(p.read_bytes()), 'sources': rec.get('sources')}
                    cal = rec.get('calendar') or json.loads((p.parent / 'calendar.json').read_text(encoding='utf-8'))
                    break
        if not facts: raise SystemExit('Không tìm thấy nguồn thực đơn trong Jarvis cũ')
        cal_posts = {x['post']: x for x in (cal.get('posts') if isinstance(cal, dict) else cal)}
        blob = json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()
        c.execute('INSERT INTO job(id,title,paused,facts,facts_sha,facts_source,created) VALUES(?,?,?,?,?,?,?)',
                  (JOB, 'RAW Content Engine — Raw Sushi Bar Stockton, 10 bài, 3 ngày/bài', 0, blob.decode(), sha(blob),
                   json.dumps(facts_source, ensure_ascii=False), now()))
        for r in rows:
            n = r['post']; meta = cal_posts.get(n, {})
            if r['status'] == 'completed': st = 'done_legacy'
            elif r['status'] == 'needs_review': st = 'needs_direction'
            else: st = 'needs_direction'
            folder = str(LEGACY_GOALS / r['task_id']) if r['task_id'] else None
            c.execute('INSERT INTO posts(post,angle,working_title,status,legacy_task,folder,error,updated) VALUES(?,?,?,?,?,?,?,?)',
                      (n, meta.get('angle'), meta.get('working_title'), st, r['task_id'], folder, r['error'], now()))
        log(c, 'job_imported', {'from': str(LEGACY_DB), 'posts': len(rows), 'facts_sha256': sha(blob),
                                'note': 'Bài 4 cũ đã bị dừng vì nội dung thiếu căn cứ; chờ chủ chiến dịch chốt hướng. Quyền đăng: tắt.'})
    render()
    return {'job': JOB, 'imported': len(rows)}


# ---------------------------------------------------------------- điều khiển (từ kênh chat / CLI)
def control(action, post=None, text=None, actor='chủ chiến dịch', channel='cli', expected_revision=None):
    with tx() as c:
        j = job(c)
        if action == 'pause':
            c.execute('UPDATE job SET paused=1 WHERE id=?', (JOB,)); log(c, 'paused', text or '', None, actor, channel)
            msg = f'{JOB}: đã tạm dừng. Lượt chạy kế tiếp sẽ bỏ qua.'
        elif action == 'resume':
            c.execute('UPDATE job SET paused=0 WHERE id=?', (JOB,)); log(c, 'resumed', text or '', None, actor, channel)
            msg = f'{JOB}: đã chạy tiếp.' + ('' if j['direction'] else ' Vẫn chờ chủ chiến dịch chốt hướng (/raw huong ...).')
        elif action == 'direction':
            if not text or len(text.strip()) < 5: raise ValueError('Cần nội dung hướng mới')
            c.execute('UPDATE job SET direction=?,direction_at=? WHERE id=?', (text.strip()[:1000], now(), JOB))
            base = datetime.now(VN).replace(hour=RUN_HOUR, minute=0, second=0, microsecond=0).timestamp()
            todo = c.execute("SELECT post FROM posts WHERE status IN ('needs_direction','pending') ORDER BY post").fetchall()
            for i, r in enumerate(todo):
                c.execute("UPDATE posts SET status='pending',due=?,updated=? WHERE post=?", (base + i * CADENCE_DAYS * 86400, now(), r['post']))
            log(c, 'direction_changed', {'direction': text.strip()[:1000], 'replanned_posts': [r['post'] for r in todo],
                                         'first_due': vn(base), 'note': 'Không chạy dồn bài lỡ; mỗi 3 ngày một bài.'}, None, actor, channel)
            msg = f'{JOB}: đã đổi hướng. Lên lại lịch {len(todo)} bài, bài đầu đến hạn {vn(base)}.'
        elif action in ('approve', 'reject', 'retry'):
            if type(post) is not int or not 1 <= post <= 10:
                raise ValueError('Cần số bài từ 1 đến 10')
            p = c.execute('SELECT * FROM posts WHERE post=?', (int(post),)).fetchone()
            if not p: raise ValueError('Không có bài này')
            if type(expected_revision) is not int or expected_revision < 1:
                raise ValueError('Cần phiên bản người dùng muốn thao tác (vN); không tự chọn phiên bản mới nhất')
            if expected_revision != p['revision']:
                raise ValueError(f'Phiên bản đã thay đổi: yêu cầu v{expected_revision}, hiện tại v{p["revision"]}. Hãy xem lại trước khi thao tác.')
            if action == 'approve':
                if p['status'] != 'awaiting_review': raise ValueError(f'Bài {post} không ở trạng thái chờ duyệt ({LABEL.get(p["status"])})')
                o = c.execute('SELECT qa_passed FROM outputs WHERE post=? AND revision=? ORDER BY id DESC LIMIT 1', (p['post'], p['revision'])).fetchone()
                if not o or o['qa_passed'] != 1: raise ValueError(f'Bài {post} phiên bản {p["revision"]} chưa đạt QA — không duyệt được. Dùng /raw tuchoi {post} v{p["revision"]} <góp ý> để làm lại.')
                c.execute("UPDATE posts SET status='approved',updated=? WHERE post=?", (now(), p['post']))
                c.execute("UPDATE outputs SET status='approved' WHERE post=? AND revision=?", (p['post'], p['revision']))
                log(c, 'approved', {'revision': p['revision'], 'publish': 'KHÔNG — quyền đăng vẫn tắt'}, p['post'], actor, channel)
                msg = f'{JOB}: đã duyệt bài {post} (phiên bản {p["revision"]}). Chưa đăng — quyền đăng tắt.'
            elif action == 'reject':
                if p['status'] not in ('awaiting_review', 'qa_failed'): raise ValueError(f'Bài {post} không ở trạng thái chờ duyệt ({LABEL.get(p["status"])})')
                fb = text or ''
                if p['status'] == 'qa_failed' and p['folder'] and (Path(p['folder']) / 'receipt.json').exists():
                    bad = [x['check'] for x in json.loads((Path(p['folder']) / 'receipt.json').read_text(encoding='utf-8'))['qa'] if not x['pass']]
                    fb = (fb + ' | ' if fb else '') + 'Sửa lỗi QA: ' + '; '.join(bad) + ' (tên món phải khớp nguyên văn thực đơn nguồn)'
                c.execute("UPDATE posts SET status='rejected',feedback=?,due=?,updated=? WHERE post=?", (fb, now(), now(), p['post']))
                c.execute("UPDATE outputs SET status='rejected' WHERE post=? AND revision=?", (p['post'], p['revision']))
                log(c, 'rejected', {'revision': p['revision'], 'reason': fb}, p['post'], actor, channel)
                msg = f'{JOB}: đã từ chối bài {post}. Lượt chạy kế tiếp làm lại theo góp ý.'
            else:
                if p['status'] != 'failed': raise ValueError(f'Bài {post} không bị lỗi ({LABEL.get(p["status"])})')
                c.execute("UPDATE posts SET status='pending',error=NULL,due=?,updated=? WHERE post=?", (now(), now(), p['post']))
                log(c, 'retry_authorized', text or '', p['post'], actor, channel)
                msg = f'{JOB}: cho phép thử lại bài {post} ở lượt chạy kế tiếp.'
        else:
            raise ValueError('Lệnh không hợp lệ')
    render()
    return msg


# ---------------------------------------------------------------- lượt chạy theo lịch
def tick(at=None):
    t = at or now(); today = vn_day(t)
    with tx() as c:
        j = job(c)
        for p in c.execute("SELECT post FROM posts WHERE status='drafting' AND lease<?", (t - STALE_DRAFTING,)).fetchall():
            c.execute("UPDATE posts SET status='failed',error='Lượt trước bị ngắt giữa chừng (máy/gateway khởi động lại). Không tự chạy lại.' WHERE post=?", (p['post'],))
            c.execute("UPDATE outputs SET status='failed' WHERE post=? AND status='drafting'", (p['post'],))
            log(c, 'interrupted_marked_failed', '', p['post'])
        def skip(reason, kind):
            last = c.execute('SELECT kind,detail,at FROM activity ORDER BY id DESC LIMIT 1').fetchone()
            if not (last and last['kind'] == kind and vn_day(last['at']) == today): log(c, kind, reason)
            return {'job': JOB, 'produced': False, 'reason': reason}
        if j['paused']: result = skip('Đang tạm dừng — bỏ qua lượt này.', 'tick_skipped_paused')
        elif not j['direction']: result = skip('Chờ người phụ trách chốt hướng — không làm bài.', 'tick_blocked_direction')
        elif c.execute("SELECT 1 FROM posts WHERE status='failed'").fetchone():
            result = skip('Có bài lỗi chờ chủ chiến dịch cho thử lại (/raw thulai N vR) — không làm bài mới.', 'tick_blocked_failed')
        elif c.execute("SELECT 1 FROM posts WHERE status IN ('awaiting_review','drafting','qa_failed')").fetchone():
            result = skip('Có bản đang chờ duyệt/QA trượt/đang làm — không làm bài mới.', 'tick_waiting_review')
        elif c.execute('SELECT 1 FROM outputs WHERE day=?', (today,)).fetchone():
            result = skip('Hôm nay đã có một đầu ra.', 'tick_period_used')
        else:
            p = c.execute("SELECT * FROM posts WHERE status IN ('rejected','pending') AND due<=? ORDER BY post LIMIT 1", (t,)).fetchone()
            if not p:
                nxt = c.execute("SELECT post,due FROM posts WHERE status='pending' ORDER BY due LIMIT 1").fetchone()
                if not c.execute("SELECT 1 FROM posts WHERE status NOT IN ('done_legacy','approved')").fetchone():
                    result = skip('Đủ 10 bài — chiến dịch hoàn tất.', 'campaign_completed')
                else:
                    result = {'job': JOB, 'produced': False, 'reason': f'Chưa đến hạn (bài {nxt["post"]}: {vn(nxt["due"])})' if nxt else 'Không có bài đến hạn'}
            else:
                rev = p['revision'] + 1; key = f'{JOB}:post{p["post"]}:rev{rev}'
                folder = STATE / JOB / f'post-{p["post"]:02d}' / f'rev-{rev}'
                c.execute('INSERT INTO outputs(post,revision,period_key,day,created,folder,status) VALUES(?,?,?,?,?,?,?)',
                          (p['post'], rev, key, today, t, str(folder), 'drafting'))
                c.execute("UPDATE posts SET status='drafting',revision=?,lease=?,folder=?,updated=? WHERE post=?", (rev, t, str(folder), t, p['post']))
                log(c, 'draft_started', {'revision': rev, 'key': key}, p['post'])
                result = {'job': JOB, 'start': dict(p), 'revision': rev, 'folder': str(folder), 'direction': j['direction'],
                          'facts': json.loads(j['facts']), 'facts_sha': j['facts_sha']}
    if 'start' not in result:
        render(); return result
    p = result['start']; rev = result['revision']; folder = Path(result['folder'])
    try:
        out = produce(p, rev, folder, result['direction'], result['facts'], result['facts_sha'])
        with tx() as c:
            st = 'awaiting_review' if out['qa_passed'] else 'qa_failed'
            changed = c.execute("UPDATE posts SET status=?,error=NULL,lease=NULL,updated=? WHERE post=? AND revision=? AND status='drafting' AND lease=?", (st, now(), p['post'], rev, t)).rowcount
            if changed != 1:
                log(c, 'stale_worker_ignored', {'revision': rev, 'outcome': 'completed'}, p['post'])
                return {'job': JOB, 'produced': False, 'post': p['post'], 'revision': rev, 'reason': 'Lượt chạy cũ đã mất quyền cập nhật trạng thái.'}
            c.execute("UPDATE outputs SET status=?,qa_passed=? WHERE post=? AND revision=?", (st, int(out['qa_passed']), p['post'], rev))
            log(c, 'draft_ready' if out['qa_passed'] else 'draft_qa_failed', {'revision': rev, 'qa_passed': out['qa_passed'], 'preview': out['preview'], 'publish': False}, p['post'])
        msg = {'job': JOB, 'produced': True, 'post': p['post'], 'revision': rev, **out}
    except Exception as error:
        with tx() as c:
            changed = c.execute("UPDATE posts SET status='failed',error=?,lease=NULL,updated=? WHERE post=? AND revision=? AND status='drafting' AND lease=?", (str(error)[:500], now(), p['post'], rev, t)).rowcount
            if changed != 1:
                log(c, 'stale_worker_ignored', {'revision': rev, 'outcome': 'failed'}, p['post'])
                return {'job': JOB, 'produced': False, 'post': p['post'], 'revision': rev, 'reason': 'Lỗi thuộc lượt chạy cũ; trạng thái mới được giữ nguyên.'}
            c.execute("UPDATE outputs SET status='failed' WHERE post=? AND revision=?", (p['post'], rev))
            log(c, 'draft_failed', str(error)[:500], p['post'])
        msg = {'job': JOB, 'produced': False, 'post': p['post'], 'revision': rev, 'error': str(error)[:500]}
    render()
    try: msg['notify'] = announce(msg)
    except Exception as err: msg['notify'] = 'failed: ' + str(err)[:200]
    render(); return msg


# ---------------------------------------------------------------- làm một bản nháp
def gateway_token():
    tok = os.environ.get('OPENCLAW_GATEWAY_TOKEN')
    if tok: return tok
    return json.loads(OPENCLAW_CFG.read_text(encoding='utf-8'))['gateway']['auth']['token']


def ask_mi(prompt, session):
    validate_environment()
    if FAKE:
        return json.dumps({'title': 'Stockton Sushi Night: Dragon Roll & Garlic Edamame', 'slug': 'stockton-dragon-roll-night',
            'excerpt': 'A relaxed Stockton evening built around the Dragon Roll.', 'hero_copy': 'Stockton, meet your new favorite roll.',
            'cta': 'See the Stockton menu', 'meta_description': 'Plan a Stockton sushi night with the Dragon Roll and Garlic Edamame at Raw Sushi Bar.',
            'alt_text': 'Dragon roll with eel and avocado on a dark plate', 'image_prompt': 'Dragon roll with BBQ eel and avocado on a dark plate',
            'menu_names': ['Dragon Roll', 'Garlic Edamame'], 'sections': [{'heading': 'Why the Dragon Roll', 'paragraphs': [
            'The Dragon Roll pairs tempura shrimp and avocado with BBQ eel and teriyaki sauce.', 'Start with Garlic Edamame, sauteed in a special garlic sauce.']}]})
    body = json.dumps({'model': 'openclaw/default', 'user': session, 'messages': [{'role': 'user', 'content': prompt}]}).encode()
    req = Request(OPENCLAW_URL + '/v1/chat/completions', data=body, headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + gateway_token(), 'x-openclaw-session-key': session})
    with urlopen(req, timeout=900) as r:
        return json.load(r)['choices'][0]['message']['content']


def make_image(prompt, target):
    validate_environment()
    if FAKE:
        import base64
        target.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==') * 1)
        return {'model': 'fake'}
    cmd = [str(NODE), str(OPENCLAW_MJS), 'infer', 'image', 'generate', '--model', IMAGE_MODEL, '--prompt', prompt,
           '--output', str(target), '--timeout-ms', '300000', '--json']
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=420)
    if r.returncode != 0 or not target.exists():
        raise RuntimeError('Tạo ảnh lỗi: ' + (r.stderr or r.stdout)[-400:])
    return {'model': IMAGE_MODEL}


def parse_json(text):
    m = re.search(r'\{.*\}', text, re.S)
    if not m: raise RuntimeError('Mi không trả JSON bài viết')
    return json.loads(m.group(0))


BANNED = re.compile(r'\$\s?\d|\d+\s?%|\bfree\b|discount|coupon|happy hour|\bopen (daily|until|from)\b|\b\d{1,2}\s?(am|pm)\b|\(\d{3}\)|\bbest in\b|#1\b', re.I)


def qa(article, facts, image):
    names = {m['name'] for m in facts['menu']}
    text = ' '.join([article.get(k, '') for k in ('title', 'excerpt', 'hero_copy', 'cta', 'meta_description')] +
                    [s.get('heading', '') + ' ' + ' '.join(s.get('paragraphs', [])) for s in article.get('sections', [])])
    rolls = set(re.findall(r"((?:[A-Z][\w']+ )+Roll)\b", text))
    checks = [
        ('Đủ trường nội dung', all(article.get(k) for k in ('title', 'slug', 'excerpt', 'hero_copy', 'cta', 'meta_description', 'alt_text', 'sections'))),
        ('Tiêu đề ≤ 70 ký tự', len(article.get('title', '')) <= 70),
        ('Mô tả SEO ≤ 160 ký tự', len(article.get('meta_description', '')) <= 160),
        ('Nhắc đúng chi nhánh Stockton', 'stockton' in text.lower()),
        ('Món nêu tên có trong thực đơn nguồn', bool(article.get('menu_names')) and set(article.get('menu_names', [])) <= names),
        ('Không có món cuộn ngoài thực đơn', all(any(r.endswith(n) for n in names) for r in rolls)),
        ('Không bịa giá, ưu đãi, giờ, số điện thoại', not BANNED.search(text)),
        ('Có ảnh mới', image.exists() and image.stat().st_size > 60),
        ('Chưa đăng production', True),
    ]
    return [{'check': k, 'pass': bool(v)} for k, v in checks]


def produce(p, rev, folder, direction, facts, facts_sha):
    validate_environment()
    folder.mkdir(parents=True, exist_ok=True)
    previous = []
    menu = '\n'.join(f'- {m["name"]}: {m["description"]} ({m.get("category", "")})' for m in facts['menu'])
    prompt = f'''[RAW-20261112 · bài {p["post"]} · phiên bản {rev}] Viết bản nháp blog tiếng Anh cho Raw Sushi Bar, chi nhánh Stockton, California.
Hướng của chủ chiến dịch (bắt buộc theo): {direction}
Góc bài: {p["angle"]} · tiêu đề tạm: {p["working_title"]}
{('Góp ý khi chủ chiến dịch từ chối bản trước (phải sửa): ' + p['feedback']) if p.get('feedback') else ''}
Chỉ dùng món và mô tả trong thực đơn dưới đây. Mọi tên món (đặc biệt tên có chữ "Roll") phải khớp NGUYÊN VĂN một dòng trong thực đơn; không đặt tên món mới, không nói "món đặc biệt của nhà". Không bịa giá, ưu đãi, giờ mở cửa, địa chỉ, số điện thoại, giải thưởng.
THỰC ĐƠN NGUỒN:
{menu}
Trả về DUY NHẤT một JSON: {{"title","slug","excerpt","hero_copy","cta","meta_description"(<=160),"alt_text","image_prompt"(ảnh chụp món, không chữ, không logo),"menu_names"[tên món đúng như thực đơn],"sections":[{{"heading","paragraphs":[...]}}] (3-4 mục)}}. Không đăng, không gửi gì.'''
    raw = ask_mi(prompt, f'raw-job:{ENV}:{JOB}:post{p["post"]}:rev{rev}')
    (folder / 'mi-response.txt').write_text(raw, encoding='utf-8')
    article = parse_json(raw)
    (folder / 'article.json').write_text(json.dumps(article, ensure_ascii=False, indent=1), encoding='utf-8')
    image = folder / 'hero.png'
    img_err = None
    try:
        img = make_image((article.get('image_prompt') or p['working_title']) + '. Photorealistic food photography, no text, no logos, no people faces.', image)
    except Exception as e:
        img, img_err = {'model': IMAGE_MODEL}, str(e)[:300]
    checks = qa(article, facts, image)
    passed = all(x['pass'] for x in checks)
    used = [m for m in facts['menu'] if m['name'] in set(article.get('menu_names', []))]
    receipt = {'job': JOB, 'post': p['post'], 'revision': rev, 'direction': direction, 'facts_sha256': facts_sha,
               'sources_used': used, 'image': img, 'image_error': img_err, 'qa': checks, 'qa_passed': passed,
               'production_published': False, 'created': datetime.now(VN).isoformat()}
    (folder / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding='utf-8')
    (folder / 'preview.html').write_text(preview_html(article, receipt, image), encoding='utf-8')
    return {'qa_passed': passed, 'qa_failed_checks': [x['check'] for x in checks if not x['pass']], 'preview': (folder / 'preview.html').as_uri(), 'image_error': img_err}


CSS = '''body{font-family:system-ui,Segoe UI,sans-serif;margin:0;background:#f6f5f2;color:#1d1d1f}main{max-width:980px;margin:auto;padding:16px}
.banner{background:#7a1f1f;color:#fff;padding:8px 16px;font-weight:600}.card{background:#fff;border-radius:10px;padding:16px;margin:12px 0;box-shadow:0 1px 3px #0002}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #eee;padding:6px 8px;text-align:left;vertical-align:top;font-size:14px}
.ok{color:#11743b}.bad{color:#b3261e}.pill{display:inline-block;padding:2px 8px;border-radius:10px;background:#eee;font-size:12px}
img.hero{width:100%;max-height:420px;object-fit:cover;border-radius:8px}img.th{width:84px;height:56px;object-fit:cover;border-radius:4px}
h1{font-size:22px;line-height:1.25}h2{font-size:18px}.scroll{overflow-x:auto}
@media(max-width:600px){td,th{font-size:12px;padding:4px}main{padding:8px}.posts th{display:none}.posts tr{display:block;border-bottom:1px solid #ddd;padding:6px 0}.posts td{display:inline-block;border:0;vertical-align:middle}}'''


def preview_html(a, r, image):
    e = html.escape
    secs = ''.join(f'<h3>{e(s.get("heading", ""))}</h3>' + ''.join(f'<p>{e(x)}</p>' for x in s.get('paragraphs', [])) for s in a.get('sections', []))
    qa_rows = ''.join(f'<tr><td>{e(x["check"])}</td><td class="{"ok" if x["pass"] else "bad"}">{"Đạt" if x["pass"] else "KHÔNG ĐẠT"}</td></tr>' for x in r['qa'])
    src = ''.join(f'<li><b>{e(m["name"])}</b> — {e(m["description"])}</li>' for m in r['sources_used'])
    img = f'<img class="hero" src="hero.png" alt="{e(a.get("alt_text", ""))}">' if image.exists() else f'<p class="bad">Không có ảnh: {e(r.get("image_error") or "")}</p>'
    return f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(JOB)} bài {r["post"]} v{r["revision"]}</title><style>{CSS}</style>
<div class="banner">BẢN NHÁP — CHƯA ĐĂNG · {e(JOB)} · bài {r["post"]} · phiên bản {r["revision"]}</div><main>
<div class="card">{img}<h1>{e(a.get("title", ""))}</h1><p><i>{e(a.get("hero_copy", ""))}</i></p>{secs}<p><b>{e(a.get("cta", ""))}</b></p>
<p style="color:#666;font-size:13px">SEO: {e(a.get("meta_description", ""))}</p></div>
<div class="card"><h2>QA</h2><table>{qa_rows}</table></div>
<div class="card"><h2>Nguồn (thực đơn đã khoá, sha256 {e(r["facts_sha256"][:12])}…)</h2><ul>{src}</ul><p>Hướng: {e(r["direction"])}</p></div></main>'''


# ---------------------------------------------------------------- bản cho điện thoại + tin báo
def jpeg(src, dst, size):
    from PIL import Image
    im = Image.open(src).convert('RGB'); im.thumbnail((size, size)); im.save(dst, 'JPEG', quality=80, optimize=True)
    return dst


def data_uri(path, size):
    import base64, io
    from PIL import Image
    im = Image.open(path).convert('RGB'); im.thumbnail((size, size)); b = io.BytesIO(); im.save(b, 'JPEG', quality=72, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(b.getvalue()).decode()


def phone_pack(post):
    """Tạo bản xem trước tự chứa (ảnh nhúng) + ảnh JPEG trong EXPORT; trả về (html, jpg) hoặc None."""
    c = db()
    try: p = c.execute('SELECT * FROM posts WHERE post=?', (int(post),)).fetchone()
    finally: c.close()
    if not p or not p['folder']: return None
    legacy = p['status'] == 'done_legacy'
    if not legacy and (p['revision'] < 1 or p['status'] == 'drafting'): return None
    f = Path(p['folder'])
    article_path = f / 'article.json'
    receipt_path = f / 'receipt.json'
    if not legacy and (not article_path.is_file() or not receipt_path.is_file()): return None
    a = json.loads(article_path.read_text(encoding='utf-8')) if article_path.is_file() else {}
    r = None
    if not legacy:
        r = json.loads(receipt_path.read_text(encoding='utf-8'))
        if (r.get('job'), r.get('post'), r.get('revision')) != (JOB, p['post'], p['revision']) or not isinstance(r.get('qa'), list): return None
    EXPORT.mkdir(parents=True, exist_ok=True)
    tag = f'bai-{p["post"]:02d}' + ('-jarvis' if legacy else f'-v{p["revision"]}')
    hero = f / 'hero.png'
    jpg = None
    inline_image = ''
    if hero.exists():
        jpg = jpeg(hero, EXPORT / f'{JOB}-{tag}.jpg', 1280)
        inline_image = data_uri(hero, 1100)
    if r is not None:
        body = preview_html(a, r, hero).replace('src="hero.png"', f'src="{inline_image}"')
        if not IS_PROD:
            body = body.replace('<div class="banner">', f'<div class="banner">{SANDBOX_LABEL} · ', 1)
    else:
        e = html.escape
        img = f'<img class="hero" src="{inline_image}">' if inline_image else ''
        secs = ''.join(f'<h3>{e(x.get("heading", ""))}</h3>' + ''.join(f'<p>{e(y)}</p>' for y in x.get('paragraphs', [])) for x in a.get('sections', []))
        body = (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{JOB} bài {p["post"]}</title><style>{CSS}</style>'
                f'<div class="banner">{JOB} · bài {p["post"]} · bản Jarvis cũ (đã xong, chưa đăng)</div><main><div class="card">{img}<h1>{e(a.get("title", p["working_title"] or ""))}</h1>'
                f'<p><i>{e(a.get("hero_copy", ""))}</i></p>{secs}</div></main>')
    out = EXPORT / f'{JOB}-{tag}.html'; out.write_text(body, encoding='utf-8')
    return out, jpg


def notify(text, media=()):
    if FAKE or not NOTIFY: return 'off'
    validate_environment()
    channel, to = NOTIFY.split(':', 1)
    if not IS_PROD and not text.startswith(SANDBOX_LABEL):
        text = f'{SANDBOX_LABEL} {text}'
    cmd = [str(NODE), str(OPENCLAW_MJS), 'message', 'send', '--channel', channel, '--target', to, '-m', text]
    for m in media:
        if m: cmd += ['--media', str(m)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=180)
    with tx() as c:
        log(c, 'notified' if r.returncode == 0 else 'notify_failed', {'channel': channel, 'media': [Path(m).name for m in media if m],
            'error': '' if r.returncode == 0 else (r.stderr or r.stdout)[-300:]})
    return 'ok' if r.returncode == 0 else 'failed'


def announce(msg):
    """Báo chủ chiến dịch khi có việc cần chủ chiến dịch: bản nháp mới, QA trượt, hoặc lỗi."""
    n = msg.get('post')
    if msg.get('produced'):
        pack = phone_pack(n) or (None, None)
        if not IS_PROD:
            head = 'Bản nháp thử đạt QA' if msg.get('qa_passed') else 'Bản nháp thử trượt QA'
        else:
            head = 'Bản nháp mới — chờ chủ chiến dịch duyệt' if msg.get('qa_passed') else 'Bản nháp QA TRƯỢT — không duyệt được'
        lines = [f'{JOB} · bài {n} v{msg["revision"]}: {head}. Chưa đăng.']
        if not msg.get('qa_passed'): lines.append('Lỗi QA: ' + '; '.join(msg.get('qa_failed_checks') or []))
        if msg.get('image_error'): lines.append('Ảnh lỗi: ' + msg['image_error'][:150])
        lines.append(f'Mở tệp HTML đính kèm để xem bài + QA + nguồn.')
        if IS_PROD:
            lines.append(f'Duyệt: /raw duyet {n} v{msg["revision"]} · Làm lại: /raw tuchoi {n} v{msg["revision"]} <góp ý>' if msg.get('qa_passed') else f'Làm lại: /raw tuchoi {n} v{msg["revision"]} <góp ý>')
        else:
            lines.append('Bản thử chỉ để kiểm tra, không cần thao tác trên luồng RAW thật.')
        return notify('\n'.join(lines), [pack[1], pack[0]])
    if msg.get('error'):
        retry = f' Thử lại: /raw thulai {n} v{msg["revision"]}' if IS_PROD and msg.get('revision') else ''
        return notify(f'{JOB} · bài {n}: lỗi khi làm bản nháp — {msg["error"][:200]}\nKhông tự chạy lại.{retry}')
    return 'none'


# ---------------------------------------------------------------- màn hình trạng thái
def summary():
    c = db()
    try:
        j = job(c); posts = c.execute('SELECT * FROM posts ORDER BY post').fetchall()
        acts = c.execute('SELECT * FROM activity ORDER BY id DESC LIMIT 60').fetchall()
    finally: c.close()
    return j, posts, acts


def overall(j, posts):
    if j['paused']: return 'Tạm dừng'
    if not j['direction']: return 'Chờ người phụ trách chốt hướng'
    if any(p['status'] == 'qa_failed' for p in posts): return 'QA trượt — cần chủ chiến dịch từ chối để làm lại'
    if any(p['status'] == 'awaiting_review' for p in posts): return 'Chờ người phụ trách duyệt'
    if any(p['status'] == 'failed' for p in posts): return 'Có lỗi — cần chủ chiến dịch'
    if all(p['status'] in ('done_legacy', 'approved') for p in posts): return 'Hoàn tất'
    return 'Đang chạy theo lịch'


def page_path(): return STATE / f'{JOB}.html'


def render():
    j, posts, acts = summary(); e = html.escape
    rows = ''
    for p in posts:
        f = Path(p['folder']) if p['folder'] else None; link = thumb = ''
        if f and p['status'] == 'done_legacy':
            if (f / 'index.html').exists(): link = f'<a href="{(f / "index.html").as_uri()}">xem</a>'
            if (f / 'hero.png').exists(): thumb = f'<img class="th" src="{(f / "hero.png").as_uri()}">'
        elif f and (f / 'preview.html').exists():
            link = f'<a href="{(f / "preview.html").as_uri()}">xem v{p["revision"]}</a>'
            if (f / 'hero.png').exists(): thumb = f'<img class="th" src="{(f / "hero.png").as_uri()}">'
        note = e(p['feedback'] or p['error'] or '')
        rows += f'<tr><td>{p["post"]}</td><td>{thumb}</td><td>{e(p["working_title"] or "")}</td><td><span class="pill">{e(LABEL.get(p["status"], p["status"]))}</span></td><td>{vn(p["due"])}</td><td>{link}</td><td>{note[:160]}</td></tr>'
    act = ''.join(f'<tr><td>{vn(a["at"])}</td><td>{e(a["actor"])} · {e(a["channel"])}</td><td>{e(a["kind"])}</td><td>{a["post"] or ""}</td><td>{e((a["detail"] or "")[:220])}</td></tr>' for a in acts)
    out = f'''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60"><title>{JOB}</title><style>{CSS}</style>
<div class="banner">{JOB} · {e(overall(j, posts))} · Quyền đăng: TẮT</div><main>
<div class="card"><h1>{e(j["title"])}</h1><p><b>Hướng hiện tại:</b> {e(j["direction"] or "(chưa có — gõ /raw huong ...)")}<br><b>Tạm dừng:</b> {"Có" if j["paused"] else "Không"} · <b>Cập nhật:</b> {vn(now())}</p>
<p style="font-size:13px;color:#555">Lệnh trên Telegram/Zalo/WhatsApp/Viber: /raw · /raw tamdung · /raw tieptuc · /raw huong &lt;hướng&gt; · /raw duyet N vR · /raw tuchoi N vR &lt;lý do&gt; · /raw thulai N vR</p></div>
<div class="card"><h2>10 bài</h2><div class="scroll"><table class="posts"><tr><th>#</th><th>Ảnh</th><th>Bài</th><th>Trạng thái</th><th>Hạn</th><th>Bản xem trước</th><th>Ghi chú</th></tr>{rows}</table></div></div>
<div class="card"><h2>Nhật ký hoạt động</h2><div class="scroll"><table>{act}</table></div></div></main>'''
    page_path().write_text(out, encoding='utf-8')
    try:
        EXPORT.mkdir(parents=True, exist_ok=True)
        phone = out.replace('<meta http-equiv="refresh" content="60">', '')
        for p in posts:
            if p['folder'] and (Path(p['folder']) / 'hero.png').exists():
                phone = phone.replace(f'src="{(Path(p["folder"]) / "hero.png").as_uri()}"', f'src="{data_uri(Path(p["folder"]) / "hero.png", 200)}"')
        phone = re.sub(r'<a href="file:[^"]*">([^<]*)</a>', r'\1 (gõ /raw xem N)', phone)
        (EXPORT / f'{JOB}-trang-thai.html').write_text(phone, encoding='utf-8')
    except Exception:
        pass
    return str(page_path())


def status_text():
    j, posts, acts = summary()
    lines = [f'{JOB} — {overall(j, posts)} (quyền đăng: tắt)', f'Hướng: {j["direction"] or "chưa có"}' + (' · ĐANG TẠM DỪNG' if j['paused'] else '')]
    for p in posts:
        extra = f' · hạn {vn(p["due"])}' if p['status'] in ('pending', 'rejected') and p['due'] else ''
        if p['status'] in ('awaiting_review', 'qa_failed', 'approved', 'rejected', 'failed') and p['folder']:
            extra += f' · v{p["revision"]}: {Path(p["folder"]) / "preview.html"}'
        lines.append(f'- Bài {p["post"]} v{p["revision"]}: {LABEL.get(p["status"], p["status"])}{extra}')
    lines.append('Gần nhất (giờ VN): ' + '; '.join(f'{vn(a["at"])} {a["kind"]}{" #" + str(a["post"]) if a["post"] else ""}' for a in acts[:3]))
    lines.append(f'Màn hình trên máy: {page_path()}')
    return '\n'.join(lines)


# ---------------------------------------------------------------- MCP (stdio) cho các kênh chat
TOOLS = [
    {'name': 'raw_status', 'description': f'Xem trạng thái việc RAW ({JOB}). /raw: không truyền post (kèm màn hình trạng thái). /raw xem N: truyền post=N (kèm ảnh + bản xem trước bài N). Kết quả có dòng MEDIA: — chép nguyên văn từng dòng MEDIA: vào cuối câu trả lời, mỗi dòng riêng, không bọc định dạng.',
     'inputSchema': {'type': 'object', 'properties': {'post': {'type': 'integer', 'minimum': 1, 'maximum': 10}}, 'additionalProperties': False}},
    {'name': 'raw_control', 'description': f'Chỉ khi chủ chiến dịch ra lệnh rõ ràng: điều khiển việc RAW ({JOB}). action: pause, resume, direction, approve, reject, retry. approve/reject/retry cần post và expected_revision đúng phiên bản người dùng đã chọn (/raw duyet N vR). Không có lệnh đăng bài.',
     'inputSchema': {'type': 'object', 'properties': {'action': {'type': 'string', 'enum': ['pause', 'resume', 'direction', 'approve', 'reject', 'retry']},
         'post': {'type': 'integer', 'minimum': 1, 'maximum': 10}, 'text': {'type': 'string', 'maxLength': 1000},
         'expected_revision': {'type': 'integer', 'minimum': 1, 'description': 'Phiên bản người dùng đã chọn cho approve/reject/retry; không tự lấy phiên bản mới nhất thay ý người dùng.'},
         'channel': {'type': 'string', 'enum': ['telegram', 'zalo', 'whatsapp', 'viber', 'web', 'cli'], 'description': 'Kênh chủ chiến dịch đang nhắn, lấy từ [Kênh: ...]'}},
         'required': ['action', 'channel'], 'additionalProperties': False}},
]


def mcp_response(req):
    m, params = mcp_protocol.validate_request(req)
    if 'id' not in req:
        return None
    if m == 'initialize':
        return {'protocolVersion': mcp_protocol.validate_initialize(params), 'serverInfo': {'name': 'mi-raw', 'version': '1.1.0'}, 'capabilities': {'tools': {}}}
    if m in ('ping', 'tools/list'):
        if set(params) - {'_meta'}:
            raise mcp_protocol.JsonRpcError(-32602, 'Unsupported parameters')
        return {} if m == 'ping' else {'tools': TOOLS}
    if m != 'tools/call':
        raise mcp_protocol.JsonRpcError(-32601, 'Method not found')
    if set(params) - {'name', 'arguments', '_meta'} or not isinstance(params.get('name'), str) or not isinstance(params.get('arguments', {}), dict):
        raise mcp_protocol.JsonRpcError(-32602, 'Invalid tools/call parameters')
    name = params['name']; a = params.get('arguments', {})
    tool = next((item for item in TOOLS if item['name'] == name), None)
    if tool is None:
        raise mcp_protocol.JsonRpcError(-32602, 'Unknown tool')
    try:
        mcp_protocol.validate_input(a, tool['inputSchema'])
        return call_project_tool(name, a)
    except mcp_protocol.InputValidationError as error:
        return mcp_protocol.tool_error(str(error))
    except (ValueError, SystemExit) as error:
        return mcp_protocol.tool_error('Không thực hiện: ' + str(error))
    except Exception as error:
        return mcp_protocol.tool_error(f'Không thực hiện ({type(error).__name__}); xem chẩn đoán cục bộ trước khi thử lại.')


def call_project_tool(name, a):
    if name == 'raw_status':
        text = status_text()
        if a.get('post'):
            pack = phone_pack(a['post'])
            text += ('\n\nGửi kèm bài ' + str(a['post']) + ':\n' + '\n'.join('MEDIA:' + str(m) for m in pack if m)) if pack else f'\n\nBài {a["post"]} chưa có bản xem trước để gửi.'
        else:
            render(); text += '\n\nGửi kèm màn hình trạng thái:\nMEDIA:' + str(EXPORT / f'{JOB}-trang-thai.html')
    elif name == 'raw_control':
        act = a.get('action')
        if act in ('approve', 'reject', 'retry') and not a.get('post'): raise ValueError('Thiếu số bài')
        if a.get('channel') not in ('telegram', 'zalo', 'whatsapp', 'viber', 'web', 'cli'):
            raise ValueError('Thiếu tham số channel — gọi lại kèm channel đúng kênh trong [Kênh: ...] (telegram/zalo/whatsapp/viber)')
        text = control(act, a.get('post'), a.get('text'), 'chủ chiến dịch', a['channel'], a.get('expected_revision')) + '\n\n' + status_text()
    else: raise ValueError('Unknown tool')
    return {'content': [{'type': 'text', 'text': text}]}


def serve():
    mcp_protocol.serve(mcp_response)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(); ap.add_argument('cmd'); ap.add_argument('args', nargs='*')
    ap.add_argument('--by', default='chủ chiến dịch'); ap.add_argument('--channel', default='cli'); ap.add_argument('--json', action='store_true')
    ap.add_argument('--revision', type=int, help='Required reviewed revision for approve/reject/retry')
    o = ap.parse_args(); a = o.args
    if o.cmd == 'init': print(json.dumps(init(), ensure_ascii=False))
    elif o.cmd == 'status': print(status_text())
    elif o.cmd == 'render': print(render())
    elif o.cmd == 'phone': print(phone_pack(int(a[0])))
    elif o.cmd == 'mcp': serve()
    elif o.cmd == 'tick':
        r = tick(); r.pop('facts', None); print(json.dumps(r, ensure_ascii=False))
    elif o.cmd in ('pause', 'resume'): print(control(o.cmd, None, ' '.join(a) or None, o.by, o.channel))
    elif o.cmd == 'direction': print(control('direction', None, ' '.join(a), o.by, o.channel))
    elif o.cmd in ('approve', 'retry'): print(control(o.cmd, int(a[0]), ' '.join(a[1:]) or None, o.by, o.channel, o.revision))
    elif o.cmd == 'reject': print(control('reject', int(a[0]), ' '.join(a[1:]), o.by, o.channel, o.revision))
    else: raise SystemExit('Lệnh không hợp lệ')


if __name__ == '__main__':
    main()
