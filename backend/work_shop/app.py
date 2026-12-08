import os, sqlite3, uuid, secrets, hashlib, hmac, smtplib
from email.message import EmailMessage
from urllib.parse import urlparse

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
USE_POSTGRES = bool(DATABASE_URL)
if USE_POSTGRES:
    import psycopg
    from psycopg.rows import dict_row
    DB_INTEGRITY_ERROR = psycopg.IntegrityError
else:
    DB_INTEGRITY_ERROR = sqlite3.IntegrityError
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import Flask, g, request, redirect, url_for, session, flash, render_template_string, abort, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'local-demo-change-this-secret')
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = os.environ.get('COOKIE_SECURE', '0') == '1'
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024
UPLOAD_DIR = os.environ.get('LICENSE_UPLOAD_DIR', os.path.join(os.path.dirname(__file__), 'private_uploads', 'licenses'))
os.makedirs(UPLOAD_DIR, exist_ok=True)
STATIC_DIR = os.path.join(os.path.dirname(__file__), 'static')
os.makedirs(STATIC_DIR, exist_ok=True)
ALLOWED_LICENSE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}
def valid_image_upload(file, extension):
    header=file.stream.read(16)
    file.stream.seek(0)
    if extension == 'png': return header.startswith(b'\x89PNG\r\n\x1a\n')
    if extension in ('jpg','jpeg'): return header.startswith(b'\xff\xd8\xff')
    if extension == 'webp': return header.startswith(b'RIFF') and header[8:12] == b'WEBP'
    return False
DB = os.environ.get('SQLITE_PATH', os.path.join(os.path.dirname(__file__), 'workshop.db'))
class PostgresCompat:
    """Small adapter so the existing parameterized SQL works on PostgreSQL."""
    def __init__(self, conn): self.conn = conn
    def execute(self, sql, params=()): return self.conn.execute(sql.replace('?', '%s'), params)
    def executemany(self, sql, rows): return self.conn.cursor().executemany(sql.replace('?', '%s'), rows)
    def executescript(self, script):
        for statement in script.split(';'):
            if statement.strip(): self.conn.execute(statement)
    def commit(self): self.conn.commit()
    def close(self): self.conn.close()
def connect_db():
    if USE_POSTGRES:
        dsn = DATABASE_URL.replace('postgres://', 'postgresql://', 1) if DATABASE_URL.startswith('postgres://') else DATABASE_URL
        return PostgresCompat(psycopg.connect(dsn, row_factory=dict_row, sslmode='require'))
    conn=sqlite3.connect(DB); conn.row_factory=sqlite3.Row; conn.execute('PRAGMA foreign_keys=ON'); return conn
def getdb():
    if 'db' not in g: g.db = connect_db()
    return g.db
@app.teardown_appcontext
def close_db(e=None):
    c=g.pop('db',None)
    if c: c.close()
def init_db():
    c=connect_db()
    if not USE_POSTGRES: c.execute('PRAGMA foreign_keys=ON')
    schema_sql = '''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member', title TEXT DEFAULT 'Aviation Professional', company TEXT DEFAULT '', location TEXT DEFAULT '', bio TEXT DEFAULT '', account_type TEXT NOT NULL DEFAULT 'professional', student_number TEXT DEFAULT '', license_number TEXT DEFAULT '', profession TEXT DEFAULT '', resume TEXT DEFAULT '', license_image TEXT DEFAULT '', license_status TEXT NOT NULL DEFAULT 'not_required', license_review_note TEXT DEFAULT '', created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, content TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'Industry Update', status TEXT NOT NULL DEFAULT 'published', created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, content TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS connections(id INTEGER PRIMARY KEY, requester_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, addressee_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, status TEXT NOT NULL DEFAULT 'pending', UNIQUE(requester_id,addressee_id));
    CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', job_type TEXT NOT NULL DEFAULT 'Full-time', description TEXT NOT NULL, qualifications TEXT DEFAULT '', application_email TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'published', created_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS job_applications(id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, message TEXT DEFAULT '', created_at TEXT NOT NULL, UNIQUE(job_id,user_id));
    CREATE TABLE IF NOT EXISTS forum_questions(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL, body TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'General AMT', status TEXT NOT NULL DEFAULT 'published', created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS forum_replies(id INTEGER PRIMARY KEY, question_id INTEGER NOT NULL REFERENCES forum_questions(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS career_resources(id INTEGER PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL, sort_order INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS licensing_guidelines(id INTEGER PRIMARY KEY, title TEXT NOT NULL, authority TEXT NOT NULL, summary TEXT NOT NULL, details TEXT NOT NULL, source_url TEXT DEFAULT '', sort_order INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT DEFAULT NULL);
    CREATE TABLE IF NOT EXISTS password_reset_codes(email TEXT PRIMARY KEY, code_hash TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS post_likes(id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL, UNIQUE(post_id,user_id));
    CREATE TABLE IF NOT EXISTS post_shares(id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL, UNIQUE(post_id,user_id));
    CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL, kind TEXT NOT NULL, message TEXT NOT NULL, target_url TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT DEFAULT NULL);
    CREATE TABLE IF NOT EXISTS user_section_reads(user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, section TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY(user_id,section));'''
    if USE_POSTGRES: schema_sql = schema_sql.replace('INTEGER PRIMARY KEY', 'SERIAL PRIMARY KEY')
    c.executescript(schema_sql)
    # Backward-compatible migration for existing local SQLite databases.
    existing = ({'account_type','student_number','license_number','profession','resume','license_image','license_status','license_review_note'} if USE_POSTGRES else {row[1] for row in c.execute('PRAGMA table_info(users)').fetchall()})
    for col, definition in [('account_type', "TEXT NOT NULL DEFAULT 'professional'"), ('student_number', "TEXT DEFAULT ''"), ('license_number', "TEXT DEFAULT ''"), ('profession', "TEXT DEFAULT ''"), ('resume', "TEXT DEFAULT ''"), ('license_image', "TEXT DEFAULT ''"), ('license_status', "TEXT NOT NULL DEFAULT 'not_required'"), ('license_review_note', "TEXT DEFAULT ''")]:
        if col not in existing:
            c.execute(f'ALTER TABLE users ADD COLUMN {col} {definition}')
    if not c.execute('SELECT id FROM users LIMIT 1').fetchone():
        now=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        if USE_POSTGRES:
            admin_email=os.environ.get('BOOTSTRAP_ADMIN_EMAIL','').strip().lower()
            admin_password=os.environ.get('BOOTSTRAP_ADMIN_PASSWORD','')
            if not admin_email or len(admin_password) < 12:
                raise RuntimeError('Set BOOTSTRAP_ADMIN_EMAIL and a BOOTSTRAP_ADMIN_PASSWORD of at least 12 characters in the Render environment.')
            c.execute('INSERT INTO users(name,email,password_hash,role,title,company,location,bio,created_at) VALUES(?,?,?,?,?,?,?,?,?)',('Work Shop Administrator',admin_email,generate_password_hash(admin_password),'admin','Platform Administrator','Work Shop','','Manage the Work Shop community.',now))
        else:
            demo=[('Work Shop Admin','admin@workshop.local','Admin123!','admin','Platform Administrator','Work Shop','Manila, Philippines','Manage the Work Shop community.'),('Alex Santos','alex@example.com','PilotDemo123!','member','Commercial Pilot','Pacific Skies Aviation','Manila, Philippines','Commercial pilot focused on safety and the future of flight.'),('Maya Chen','maya@example.com','PilotDemo123!','member','Aircraft Maintenance Engineer','AeroWorks MRO','Clark, Philippines','Improving aircraft reliability through smart maintenance.'),('Jordan Reyes','jordan@example.com','PilotDemo123!','member','Aviation Operations Manager','Northwind Air','Cebu, Philippines','Connecting people, processes, and aviation technology.')]
            for n,e,p,r,t,co,loc,bio in demo: c.execute('INSERT INTO users(name,email,password_hash,role,title,company,location,bio,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(n,e,generate_password_hash(p),r,t,co,loc,bio,now))
            seeds=[(2,'A strong safety culture is built through everyday habits: clear communication, thoughtful reporting, and a willingness to learn from every operation. What practice has made the biggest difference in your team?','Safety & Operations'),(3,'Maintenance teams are adopting smarter digital workflows to improve traceability and reduce turnaround time. Technology matters, but disciplined processes and great people make the difference.','Maintenance & Engineering'),(4,'Aviation is a team sport. From ramp services to dispatch, engineering, cabin crew, and flight deck, every handoff contributes to a safe and reliable journey.','Industry Update')]
            for uid,content,cat in seeds:c.execute('INSERT INTO posts(user_id,content,category,status,created_at) VALUES(?,?,?, ?,?)',(uid,content,cat,'published',now))
    now=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if not c.execute('SELECT id FROM jobs LIMIT 1').fetchone():
        demo_jobs=[('Aircraft Maintenance Technician','AeroWorks MRO','Clark, Pampanga','Full-time','Support scheduled and unscheduled maintenance, inspections, and maintenance documentation under the supervision of authorized personnel.','Relevant AMT training; attention to detail; willingness to work shifts.','careers@example.com'),('Junior Aviation Technical Support','Pacific Skies Aviation','Manila, Philippines','Full-time','Help maintain digital maintenance records, coordinate technical queries, and support aviation operations teams.','Technical or aviation-related degree; strong communication and documentation skills.','careers@example.com'),('Aircraft Maintenance Trainee','Northwind Air','Cebu, Philippines','Internship','Entry-level opportunity to learn maintenance workflows, safety practices, and technical record keeping.','Interest in aircraft maintenance; currently enrolled in or graduate of a relevant program.','careers@example.com')]
        for title,company,loc,jtype,desc,quals,email in demo_jobs:
            c.execute("INSERT INTO jobs(title,company,location,job_type,description,qualifications,application_email,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,'published',1,?)",(title,company,loc,jtype,desc,quals,email,now))
    if not c.execute('SELECT id FROM career_resources LIMIT 1').fetchone():
        resources=[('Understanding the AMT career path','Career Basics','Explore common entry points and growth paths in aircraft maintenance.','Research approved training options, understand the role of maintenance organizations, build practical experience under appropriate supervision, and keep records of training and competencies. Career pathways and job titles vary by employer and jurisdiction.',1),('Building a maintenance-ready resume','Job Readiness','Present training, hands-on experience, safety awareness, and technical skills clearly.','Highlight relevant coursework, practical training, tools and systems you have used, safety practices, documentation skills, and any applicable certificates. Be precise about your authorization level and never claim a license or sign-off privilege you do not hold.',2),('Safety, human factors, and continuing learning','Professional Development','Strengthen the habits employers value in maintenance teams.','Develop disciplined documentation habits, use approved maintenance data, follow workplace procedures, communicate clearly during handovers, and seek feedback. Treat recurrent training and human-factors awareness as part of ongoing professional development.',3),('Preparing for an aviation interview','Interview Preparation','Prepare clear examples that demonstrate judgment and a safety-first mindset.','Use concise examples about teamwork, attention to detail, learning from an error, following procedures, and escalating uncertainty. Explain what you know and when you would consult approved documentation or a qualified supervisor.',4)]
        c.executemany('INSERT INTO career_resources(title,category,summary,body,sort_order) VALUES(?,?,?,?,?)',resources)
    if not c.execute('SELECT id FROM licensing_guidelines LIMIT 1').fetchone():
        guides=[('Philippines: Aircraft Maintenance Personnel Licensing','Civil Aviation Authority of the Philippines (CAAP)','Start with the current CAAP rules and official guidance for the applicable license category.','Confirm the applicable license/rating category and current requirements directly with CAAP. Requirements can include prescribed knowledge examinations, practical experience, training, supporting records, and other category-specific conditions. This page is an orientation aid, not an official determination of eligibility.','https://caap.gov.ph/',1),('Training and experience records','Applicable aviation authority / approved training organization','Keep complete and verifiable records of education, training, and relevant maintenance experience.','Maintain organized evidence of completed training and experience. Check the current authority rules and your approved training organization or employer for the exact format, acceptable experience, logbook/signature requirements, and application process. Do not rely on this summary as a substitute for official requirements.','https://caap.gov.ph/',2),('License validity, ratings, and privileges','Applicable aviation authority','A license, rating, and authorization are not interchangeable; verify the privileges that apply.','Before performing or certifying maintenance, confirm the validity of the relevant license and ratings, applicable limitations, employer authorization, and the rules in force for the aircraft and operation. Never assume that a credential from another jurisdiction automatically grants local privileges.','https://caap.gov.ph/',3)]
        c.executemany('INSERT INTO licensing_guidelines(title,authority,summary,details,source_url,sort_order) VALUES(?,?,?,?,?,?)',guides)
    c.commit();c.close()
def signed(fn):
    @wraps(fn)
    def w(*a,**k):
        if not session.get('uid'): return redirect(url_for('login',next=request.path))
        return fn(*a,**k)
    return w
def admin_only(fn):
    @wraps(fn)
    def w(*a,**k):
        if not session.get('uid'): return redirect(url_for('login'))
        u=getdb().execute('SELECT role FROM users WHERE id=?',(session['uid'],)).fetchone()
        if not u or u['role']!='admin': abort(403)
        return fn(*a,**k)
    return w
def mark_section_seen(section):
    if not session.get('uid'): return
    now=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    c=getdb(); c.execute('INSERT INTO user_section_reads(user_id,section,last_seen) VALUES(?,?,?) ON CONFLICT(user_id,section) DO UPDATE SET last_seen=excluded.last_seen',(session['uid'],section,now)); c.commit()

def section_new_count(section, table, where_sql='1=1', params=()):
    uid=session.get('uid')
    if not uid: return 0
    seen=getdb().execute('SELECT last_seen FROM user_section_reads WHERE user_id=? AND section=?',(uid,section)).fetchone()
    if not seen: return 0
    return getdb().execute(f'SELECT COUNT(*) AS total FROM {table} WHERE {where_sql} AND created_at>?',tuple(params)+(seen['last_seen'],)).fetchone()['total']

@app.context_processor
def globals_for_templates():
    u=getdb().execute('SELECT * FROM users WHERE id=?',(session['uid'],)).fetchone() if session.get('uid') else None
    counts={'feed':0,'people':0,'jobs':0,'messages':0,'forum':0,'notifications':0}
    if u:
        counts['feed']=section_new_count('feed','posts',"status='published' AND user_id!=?",(u['id'],))
        counts['people']=section_new_count('people','users',"role='member' AND id!=?",(u['id'],))
        counts['jobs']=section_new_count('jobs','jobs',"status='published'")
        counts['messages']=getdb().execute('SELECT COUNT(*) AS total FROM messages WHERE recipient_id=? AND read_at IS NULL',(u['id'],)).fetchone()['total']
        counts['forum']=section_new_count('forum','forum_questions',"status='published' AND user_id!=?",(u['id'],))
        counts['notifications']=getdb().execute("SELECT COUNT(*) AS total FROM notifications WHERE recipient_id=? AND read_at IS NULL",(u['id'],)).fetchone()['total']
    def connection_state(a,b):
        if not a or a==b: return 'self'
        r=getdb().execute("SELECT status,requester_id,addressee_id FROM connections WHERE (requester_id=? AND addressee_id=?) OR (requester_id=? AND addressee_id=?) ORDER BY CASE WHEN status='accepted' THEN 0 WHEN status='pending' THEN 1 ELSE 2 END, id DESC LIMIT 1",(a,b,b,a)).fetchone()
        if not r: return 'none'
        if r['status']=='accepted': return 'connected'
        if r['status']=='pending': return 'pending_out' if r['requester_id']==a else 'pending_in'
        return 'none'
    return {'me':u,'tab_counts':counts,'connection_state':connection_state}

BASE=r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ title or 'Work Shop — AMT Professional Platform' }}</title><link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@600;700;800&display=swap" rel="stylesheet"><style>
:root{--navy:#071b35;--blue:#177bd0;--cyan:#7be0e8;--ink:#1b3044;--muted:#718397;--line:#e3eaf0;--bg:#f3f6f8}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px 'DM Sans',sans-serif}a{text-decoration:none;color:inherit}button,input,textarea,select{font:inherit}.bar{height:72px;background:white;border-bottom:1px solid var(--line);display:flex;align-items:center;gap:25px;padding:0 max(calc((100% - 1200px)/2),22px);position:sticky;top:0;z-index:4}.brand{font:800 21px Manrope,sans-serif;letter-spacing:-1px;white-space:nowrap}.mark{background:var(--navy);color:var(--cyan);padding:8px 10px;border-radius:10px;margin-right:9px}.brand small{display:block;font:700 8px 'DM Sans';letter-spacing:2px;color:#8495a4;margin-left:48px;margin-top:-2px}.search{display:flex;flex:1;max-width:360px}.search input{width:100%;border:0;background:#f0f4f7;padding:12px;border-radius:7px}.nav{display:flex;gap:18px;align-items:center;margin-left:auto;font-size:12px;font-weight:700;color:#66798a;white-space:nowrap}.nav a:hover{color:var(--blue)}.navcount{display:inline-grid;place-items:center;min-width:17px;height:17px;padding:0 5px;margin-left:3px;border-radius:10px;background:#e34e4e;color:white;font-size:9px;font-weight:800}.join,.btn{background:var(--blue);color:white!important;padding:11px 15px;border:0;border-radius:7px;font-weight:700;cursor:pointer}.wrap{max-width:1200px;margin:22px auto 60px;padding:0 14px}.hero{background:linear-gradient(115deg,#071b35,#0c3455 68%,#17627a);color:white;border-radius:15px;display:grid;grid-template-columns:1fr .8fr;padding:45px 52px;min-height:310px;overflow:hidden;position:relative}.eyebrow{font-size:9px;letter-spacing:2px;font-weight:800;color:#78dfe6}.hero h1,.banner h1{font:800 42px/1.13 Manrope,sans-serif;letter-spacing:-1.7px;margin:22px 0 12px}.hero h1 em,.banner em{color:var(--cyan);font-style:normal}.hero p{color:#c2d3df;line-height:1.8;max-width:440px}.hero-art{position:relative;display:grid;place-items:center;font-size:100px;color:#81e4e8}.hero-art:before,.hero-art:after{content:'';position:absolute;width:300px;height:150px;border:1px solid #4c8497;border-radius:50%;transform:rotate(-25deg)}.hero-art:after{width:240px;height:220px}.hero-art span{z-index:1;transform:rotate(-15deg);text-shadow:0 0 30px #3f8d9b}.hero-note{position:absolute;bottom:14px;right:20px;font-size:8px;letter-spacing:2px;color:#8bb0c0}.ticker{display:flex;justify-content:space-between;gap:12px;padding:18px 5px;color:#718699;font-size:8px;font-weight:800;letter-spacing:1.2px;overflow:hidden;white-space:nowrap}.grid{display:grid;grid-template-columns:210px minmax(350px,1fr) 245px;gap:17px;align-items:start}.col{display:grid;gap:15px}.card{background:white;border:1px solid var(--line);border-radius:10px;overflow:hidden;box-shadow:0 6px 22px #102d4408}.cover{height:70px;background:linear-gradient(120deg,#0b2a49,#176486);position:relative}.cover:after{content:'✈';position:absolute;right:20px;top:10px;color:var(--cyan);font-size:32px}.avatar{width:40px;height:40px;border-radius:50%;display:grid;place-items:center;background:#deedf4;color:#175477;font-weight:800;border:2px solid white;flex-shrink:0}.large{width:64px;height:64px;margin:-32px auto 10px;position:relative;font-size:22px}.mini{text-align:center;padding-bottom:18px}.mini h3{font-size:13px;margin:0 8px 5px}.mini p{font-size:10px;color:var(--muted);margin:0 10px 12px;line-height:1.5}.mini .sub{display:block;padding-top:13px;border-top:1px solid var(--line);color:var(--blue);font-weight:700;font-size:11px}.pad{padding:17px}.smallcap{font-size:9px;letter-spacing:1.3px;font-weight:800;color:#718699}.quick a{display:block;padding-top:14px;font-size:11px;color:#5c7083}.sectionhead{display:flex;align-items:end;justify-content:space-between;margin:4px 0}.sectionhead h2{font:800 22px Manrope;margin:7px 0 0}.muted{color:var(--muted);font-size:11px}.composer{padding:17px}.composer textarea{width:100%;min-height:80px;border:1px solid var(--line);border-radius:7px;padding:12px;resize:vertical}.row{display:flex;align-items:center;gap:9px}.composer .row{margin-bottom:12px}.composer-tools{display:flex;gap:7px;margin-top:9px}.composer-tools select{flex:1;min-width:0;border:1px solid var(--line);border-radius:6px;padding:9px;font-size:10px}.post{padding:17px 17px 0}.posthead{display:flex;gap:10px;align-items:center}.posthead .who{flex:1;min-width:0}.who strong,.who small{display:block}.who strong{font-size:12px}.who small{font-size:9px;color:var(--muted);margin-top:4px}.pill{display:inline-block;background:#eaf5fb;color:#1a719a;font-size:8px;font-weight:800;padding:5px 7px;border-radius:4px;margin-top:14px}.content{font-size:12px;line-height:1.8;white-space:pre-wrap;margin:12px 0 16px}.postmeta{border-top:1px solid #edf1f4;border-bottom:1px solid #edf1f4;padding:11px 0;display:flex;justify-content:space-between;font-size:9px;color:#8494a2}.actions{display:flex;justify-content:space-around}.actions button{border:0;background:white;color:#667b8c;padding:12px;cursor:pointer;font-weight:700;font-size:10px}.actions button:hover,.actions .active{color:var(--blue)}.identity-badge{display:inline-block;vertical-align:middle;background:#e9f4fb;color:#1768a8;border:1px solid #cfe5f3;border-radius:12px;padding:3px 6px;font:700 9px 'DM Sans',sans-serif;white-space:nowrap}.posted-comment{display:flex;gap:8px;padding:10px 0;border-top:1px solid #edf1f4}.comment-avatar{width:28px;height:28px;border-radius:50%;background:#e4eef5;color:#175477;display:grid;place-items:center;font-weight:800;font-size:11px;flex-shrink:0}.posted-comment-body{min-width:0;flex:1;background:#f6f9fb;border-radius:8px;padding:9px 11px}.posted-comment-body strong{font-size:10px}.posted-comment-body p{font-size:11px;line-height:1.6;white-space:pre-wrap;margin:5px 0}.posted-comment-body small{font-size:9px;color:var(--muted)}.comment{display:flex;gap:8px;padding:10px 0}.comment input{flex:1;min-width:0;border:1px solid var(--line);border-radius:18px;padding:9px 12px;font-size:10px}.comment button{border:0;border-radius:50%;background:var(--navy);color:white;width:32px;cursor:pointer}.brief{background:linear-gradient(145deg,#09213b,#14516d);color:white;padding:20px}.brief h3{font:700 19px/1.35 Manrope;margin:15px 0 8px}.brief p{font-size:10px;color:#c0d2dc;line-height:1.7}.person{display:flex;align-items:center;gap:9px;padding:13px 0;border-bottom:1px solid #edf1f4}.person strong,.person small{display:block}.person strong{font-size:10px}.person small{font-size:9px;color:var(--muted);margin-top:4px}.person .avatar{width:33px;height:33px}.people-link{display:block;margin-top:14px;color:var(--blue);font-size:10px;font-weight:800}.profile-link{color:inherit;text-decoration:none}.profile-link:hover{color:var(--blue);text-decoration:underline}.profile-layout{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:18px;margin-top:16px;align-items:start}.profile-cover{height:120px}.profile-main{padding:0 26px 26px}.profile-avatar{width:82px;height:82px;margin-top:-41px;position:relative;font-size:28px}.profile-main h1{font:800 26px Manrope;margin:12px 0 6px}.profile-title{font-weight:700;color:#536a7c;margin:6px 0}.profile-section{border-top:1px solid var(--line);padding-top:18px;margin-top:20px}.profile-section h2{font:700 17px Manrope;margin:0 0 10px}.profile-text{font-size:12px;line-height:1.8;white-space:pre-wrap;overflow-wrap:anywhere}.profile-post{border-bottom:1px solid #edf1f4;padding:12px 0}.profile-post:last-child{border-bottom:0}.profile-sidebar p{font-size:11px;line-height:1.7;margin:16px 0}.profile-page{margin-top:18px}.tag{display:inline-block;background:#eaf5fb;color:#1a719a;font-size:9px;font-weight:800;padding:5px 7px;border-radius:4px}.flash{max-width:1200px;margin:12px auto 0;padding:12px 16px;background:#e3f6ec;color:#206943;border-radius:7px}.flash.error{background:#ffedea;color:#a33425}.banner{padding:42px max(calc((100% - 1100px)/2),24px);background:linear-gradient(110deg,#071b35,#124a68);color:white}.banner h1{font-size:35px;margin:14px 0}.directory{max-width:1100px;margin:25px auto 60px;padding:0 14px}.directory-search{display:flex;gap:10px;margin-bottom:18px}.directory-search input{flex:1;padding:12px;border:1px solid var(--line);border-radius:7px}.members{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.member{padding-bottom:18px}.member .cover{height:65px}.member-body{padding:0 18px}.member-body .large{margin-left:0}.member-body h3{font-size:14px;margin:0 0 6px}.member-body p{font-size:10px;color:var(--muted);line-height:1.6}.full{width:100%;display:block;text-align:center}.auth{max-width:950px;margin:45px auto;display:grid;grid-template-columns:1fr 390px;gap:24px;padding:0 14px}.authart{background:linear-gradient(140deg,#071b35,#14516d);color:white;border-radius:14px;padding:40px;min-height:420px}.authart h1{font:800 43px Manrope}.authform{padding:28px}.authform h2{font:800 25px Manrope}.form{display:grid;gap:13px;margin-top:20px}.form label{font-size:10px;font-weight:800;color:#516679}.form input,.form textarea,.form select{display:block;width:100%;padding:11px;border:1px solid var(--line);border-radius:6px;margin-top:6px;background:white}.form [hidden]{display:none!important}.adminlayout{display:grid;grid-template-columns:210px 1fr;max-width:1400px;margin:auto;min-height:700px}.side{background:#071b35;color:#c5d5df;padding:22px 15px}.side h3{color:white}.side a{display:block;padding:12px;border-radius:6px;font-size:11px}.side a:hover{background:#163a58}.adminmain{padding:28px;min-width:0}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:20px 0}.stat{background:white;border:1px solid var(--line);border-radius:8px;padding:16px}.stat small{font-size:8px;letter-spacing:1px;color:var(--muted)}.stat strong{display:block;font:800 28px Manrope;margin-top:10px}.tablebox{overflow:auto;background:white;border:1px solid var(--line);border-radius:8px;margin:15px 0 28px}table{border-collapse:collapse;width:100%;min-width:720px;text-align:left}th,td{padding:13px;border-bottom:1px solid #edf1f4;font-size:10px}th{font-size:8px;letter-spacing:1px;color:#718699;background:#f8fafb}td small{display:block;color:var(--muted);margin-top:4px}td strong{line-height:1.5}.status{font-size:8px;text-transform:uppercase;font-weight:800;color:#19714e;background:#e2f6ed;padding:5px;border-radius:4px}.status-draft{background:#fff1d9;color:#936b1e}.tablebtn{border:1px solid var(--line);background:white;padding:7px;border-radius:5px;font-size:9px;cursor:pointer}.danger{color:#b13e37}.foot{padding:22px;text-align:center;color:#8797a5;font-size:9px;border-top:1px solid var(--line)}.featuregrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px;margin:24px auto}.featurecard{padding:22px}.featurecard h3{font:700 18px Manrope;margin:10px 0}.featurecard p,.detail{font-size:12px;color:var(--muted);line-height:1.8}.featureicon{font-size:28px;color:var(--blue)}.formcard{padding:20px;margin-bottom:16px}.formcard input,.formcard textarea,.formcard select{width:100%;padding:11px;border:1px solid var(--line);border-radius:6px;margin:6px 0 12px}.itemlist{display:grid;gap:14px}.itemcard{padding:20px}.itemcard h3{margin:7px 0}.itemcard p{white-space:pre-wrap;line-height:1.8}.itemmeta{font-size:10px;color:var(--muted);margin:8px 0 12px}.answer{margin:12px 0 0 18px;padding:12px;border-left:3px solid #cbeaf0;background:#f7fbfd;border-radius:4px}.answer p{font-size:12px;line-height:1.7;white-space:pre-wrap}.tag{display:inline-block;background:#eaf5fb;color:#1a719a;padding:5px 8px;border-radius:4px;font-size:9px;font-weight:800}.reply-composer{margin-top:18px;padding:14px;background:#f6f9fc;border:1px solid #e1eaf1;border-radius:12px}.reply-composer-head{display:flex;align-items:center;gap:9px;margin-bottom:10px}.reply-composer-head strong{font-size:12px}.reply-composer-head small{display:block;color:var(--muted);font-size:10px;margin-top:3px}.reply-composer textarea{display:block;width:100%;min-height:88px;resize:vertical;border:1px solid #d8e3eb;background:white;border-radius:9px;padding:12px;line-height:1.6;outline:none}.reply-composer textarea:focus{border-color:var(--blue);box-shadow:0 0 0 3px #177bd01a}.reply-composer-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:10px}.reply-composer-foot small{font-size:10px;color:var(--muted)}.reply-btn{display:inline-flex;align-items:center;gap:7px}.forum-question{padding:23px}.forum-question h3{font:800 19px/1.4 Manrope;margin:12px 0}.forum-question-body{font-size:13px;line-height:1.8;white-space:pre-wrap;margin:14px 0 17px}.forum-question-top{display:flex;justify-content:space-between;align-items:center;gap:10px}.forum-replies{border-top:1px solid #e9eff4;margin-top:17px;padding-top:14px}.forum-replies-head{display:flex;align-items:center;justify-content:space-between;font-size:11px;font-weight:800;color:#5f7487;margin-bottom:8px}.answer{display:flex;gap:10px;margin:12px 0 0 0;padding:13px;background:#f7fafc;border:1px solid #e8eef3;border-left:3px solid #8bd8e2;border-radius:10px}.answer-avatar{width:32px;height:32px;flex:0 0 32px;border-radius:50%;display:grid;place-items:center;background:#e2edf5;color:#175477;font-size:11px;font-weight:800}.answer-content{min-width:0;flex:1}.answer-content p{font-size:12px;line-height:1.75;white-space:pre-wrap;margin:8px 0 0;overflow-wrap:anywhere}.answer-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.answer-head strong{font-size:11px}.answer-head small{color:var(--muted);font-size:9px}.path-tabs{display:flex;gap:8px;flex-wrap:wrap;margin:20px 0}.path-tabs a{padding:10px 14px;background:white;border:1px solid var(--line);border-radius:8px;color:#31536b;font-weight:800;font-size:11px}.path-tabs a:hover{border-color:var(--blue);color:var(--blue)}.career-intro{padding:22px;margin-bottom:18px}.career-intro h2,.path-panel h2{font:800 21px Manrope;margin:0 0 9px}.career-intro p,.path-panel p{font-size:12px;line-height:1.8;color:#607588}.path-panel{padding:22px;margin-bottom:18px;scroll-margin-top:90px}.path-step{display:grid;grid-template-columns:40px 1fr;gap:13px;position:relative;padding:14px 0}.path-step:not(:last-child):after{content:'';position:absolute;left:19px;top:51px;bottom:-3px;width:2px;background:#d8e9f1}.step-number{z-index:1;width:39px;height:39px;display:grid;place-items:center;border-radius:50%;background:#e8f5fb;color:#176da7;font-weight:800;border:1px solid #cfe5f2}.path-step h3{font:700 14px Manrope;margin:1px 0 7px}.path-step p{margin:0;white-space:pre-line}.path-note{background:#fff8e9;border:1px solid #f0dfb7;border-radius:9px;padding:13px 15px;color:#785a22;font-size:11px;line-height:1.8;margin-top:15px}.license-step{display:grid;grid-template-columns:48px 1fr;gap:14px;padding:20px 0;border-bottom:1px solid #edf1f4}.license-step:last-child{border-bottom:0}.license-icon{width:46px;height:46px;display:grid;place-items:center;background:#eaf5fb;color:#176da7;border-radius:12px;font-size:19px;font-weight:800}.license-step h3{font:700 15px Manrope;margin:2px 0 8px}.license-step p,.license-step li{font-size:12px;line-height:1.8;color:#607588}.license-step ul{padding-left:19px;margin:7px 0}.prereq-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:15px}.prereq{padding:14px;background:#f7fafc;border:1px solid #e6edf2;border-radius:9px}.prereq strong{display:block;font-size:11px;margin-bottom:5px}.prereq span{font-size:11px;line-height:1.7;color:#607588}.@media(max-width:1000px){.profile-layout{grid-template-columns:1fr}.profile-sidebar{order:-1}.grid{grid-template-columns:190px 1fr}.rightcol{display:none}.hero{margin:14px;padding:35px}.nav{gap:10px}.adminlayout{grid-template-columns:160px 1fr}.adminmain{padding:18px}}@media(max-width:700px){.bar{height:auto;flex-wrap:wrap;padding:12px;gap:12px}.search{order:3;max-width:none;flex-basis:100%}.nav{gap:10px;font-size:10px}.nav a:nth-child(n+4){display:none}.hero{grid-template-columns:1fr;padding:27px 22px}.hero h1{font-size:34px}.hero-art{min-height:120px;font-size:70px}.ticker{justify-content:flex-start}.grid{display:block;margin-top:10px}.leftcol,.rightcol{display:none}.col{margin-bottom:14px}.members{grid-template-columns:1fr}.auth{grid-template-columns:1fr;margin:20px auto}.authart{min-height:220px;padding:25px}.authart h1{font-size:34px}.stats{grid-template-columns:repeat(2,1fr)}.adminlayout{display:block}.side{display:flex;gap:5px;overflow:auto;padding:10px}.side h3{display:none}.side a{white-space:nowrap}.adminmain{padding:14px}.banner{padding:30px 20px}}
.required-star{color:#d93025;font-weight:800}
</style></head><body><header class="bar"><a class="brand" href="{{ url_for('home') }}"><span class="mark">✈</span>Work<span style="color:#177bd0"> Shop</span><small>AMT COMMUNITY</small></a><form class="search" action="{{ url_for('home') }}"><input name="q" value="{{ request.args.get('q','') }}" placeholder="Search aviation professionals and posts…"></form><nav class="nav"><a href="{{ url_for('home') }}">Feed{% if tab_counts.feed %} <span class="navcount">{{ tab_counts.feed }}</span>{% endif %}</a><a href="{{ url_for('people') }}">People{% if tab_counts.people %} <span class="navcount">{{ tab_counts.people }}</span>{% endif %}</a><a href="{{ url_for('jobs') }}">Jobs{% if tab_counts.jobs %} <span class="navcount">{{ tab_counts.jobs }}</span>{% endif %}</a><a href="{{ url_for('forum') }}">Forum{% if tab_counts.forum %} <span class="navcount">{{ tab_counts.forum }}</span>{% endif %}</a><a href="{{ url_for('careers') }}">Careers</a><a href="{{ url_for('licensing') }}">Licensing</a>{% if me %}<a href="{{ url_for('messages') }}">Messages{% if tab_counts.messages %} <span class="navcount">{{ tab_counts.messages }}</span>{% endif %}</a><a href="/notifications">Notifications{% if tab_counts.notifications %} <span class="navcount">{{ tab_counts.notifications }}</span>{% endif %}</a><a href="{{ url_for('profile') }}">My profile</a>{% if me.role=='admin' %}<a href="{{ url_for('admin') }}">CMS ↗</a>{% endif %}<a href="{{ url_for('logout') }}">Sign out</a>{% else %}<a href="{{ url_for('login') }}">Sign in</a><a class="join" href="{{ url_for('register') }}">Join network</a>{% endif %}</nav></header>{% for cat,msg in get_flashed_messages(with_categories=true) %}<div class="flash {{ cat }}">{{ msg }}</div>{% endfor %}<main>{{ body|safe }}</main><footer class="foot">✈ WORK SHOP · BUILT FOR THE PEOPLE WHO KEEP THE WORLD MOVING</footer></body></html>'''

def page(body,title='Work Shop — AMT Professional Platform'):
    return render_template_string(BASE,body=body,title=title)

@app.route('/')
def home():
    mark_section_seen('feed')
    q=request.args.get('q','').strip(); cat=request.args.get('category','')
    sql="SELECT p.*,u.name,u.title,u.company,u.location,u.account_type,u.license_status,(SELECT COUNT(*) FROM comments c WHERE c.post_id=p.id) comment_count,(SELECT COUNT(*) FROM post_likes l WHERE l.post_id=p.id) like_count,(SELECT COUNT(*) FROM post_shares sh WHERE sh.post_id=p.id) share_count,(SELECT COUNT(*) FROM post_likes ml WHERE ml.post_id=p.id AND ml.user_id=?) liked_by_me FROM posts p JOIN users u ON u.id=p.user_id WHERE p.status='published'"; args=[]
    if q: sql+=' AND (p.content LIKE ? OR u.name LIKE ? OR p.category LIKE ? OR u.company LIKE ?)';args += [f'%{q}%']*4
    if cat: sql+=' AND p.category=?';args.append(cat)
    args=[session.get('uid',-1)]+args; posts=getdb().execute(sql+' ORDER BY p.id DESC',args).fetchall(); people=getdb().execute("SELECT * FROM users WHERE role='member' ORDER BY id DESC LIMIT 4").fetchall()
    comments_by_post = {}
    for post in posts:
        comments_by_post[post['id']] = getdb().execute('SELECT c.*,u.name,u.account_type,u.license_status FROM comments c JOIN users u ON u.id=c.user_id WHERE c.post_id=? ORDER BY c.id ASC', (post['id'],)).fetchall()
    cats=['Industry Update','Safety & Operations','Maintenance & Engineering','Careers & Training','Technology']
    b='''<div class="wrap"><section class="hero"><div><div class="eyebrow">✦ THE AVIATION PROFESSIONAL NETWORK</div><h1>Your next opportunity<br>is <em>cleared for takeoff.</em></h1><p>Connect with pilots, engineers, crew, operators, and innovators shaping the future of flight.</p><a class="btn" href="/people">Explore professionals ↗</a></div><div class="hero-art"><span>✈</span><small class="hero-note">14°35′ N · 121°00′ E</small></div></section><div class="ticker"><span>✦ FLIGHT OPERATIONS</span><span>✦ AIRCRAFT ENGINEERING</span><span>✦ SAFETY CULTURE</span><span>✦ CAREER GROWTH</span><span>✦ FUTURE OF FLIGHT</span></div><section class="featuregrid"><a class="card featurecard" href="/jobs"><div class="featureicon">✈</div><h3>AMT Job Hiring</h3><p>Discover aircraft maintenance and aviation support roles, review qualifications, and apply or register interest.</p><span class="people-link">Browse opportunities →</span></a><a class="card featurecard" href="/careers"><div class="featureicon">↗</div><h3>Career Awareness</h3><p>Explore career pathways, resume tips, interview preparation, and professional development guidance.</p><span class="people-link">Explore career guides →</span></a><a class="card featurecard" href="/forum"><div class="featureicon">▤</div><h3>Query Resolution Forum</h3><p>Ask AMT questions, share experience, and learn from community replies.</p><span class="people-link">Join the discussion →</span></a><a class="card featurecard" href="/licensing"><div class="featureicon">✓</div><h3>Licensing Guidelines</h3><p>Review general licensing guidance and follow links to official aviation authority information.</p><span class="people-link">View guidelines →</span></a></section><div class="grid"><aside class="col leftcol"><section class="card mini"><div class="cover"></div>{% if me %}<div class="avatar large">{{ me.name[0] }}</div><h3>{{ me.name }}</h3><p>{% if me.account_type != 'professional' or me.license_status == 'approved' %}{{ me.title }}{% endif %}</p><a class="sub" href="/profile">View profile →</a>{% else %}<div class="avatar large">✈</div><h3>Your aviation story starts here.</h3><p>Build your professional presence and connect with the industry.</p><a class="sub" href="/register">Create your profile →</a>{% endif %}</section><section class="card pad quick"><div class="smallcap">EXPLORE THE INDUSTRY</div>{% for c in cats %}<a href="/?category={{ c|urlencode }}">✦ &nbsp;{{ c }}</a>{% endfor %}</section><section class="card pad"><div class="smallcap">YOUR COMMUNITY</div><p class="muted">Share a lesson learned, celebrate a milestone, or ask a question that moves your career forward.</p></section></aside><section class="col"><div class="sectionhead"><div><div class="smallcap">COMMUNITY PULSE</div><h2>Inside aviation</h2></div><span class="muted">{{ posts|length }} updates</span></div>'''
    if session.get('uid'):
        b+='''<section class="card composer"><div class="row"><div class="avatar">{{ me.name[0] }}</div><div><b>Ready for your next update?</b><div class="muted">Share with the aviation community</div></div></div><form method="post" action="/post"><textarea name="content" required maxlength="3000" placeholder="What's happening in your world of aviation?"></textarea><div class="composer-tools"><select name="category">{% for c in cats %}<option>{{ c }}</option>{% endfor %}</select><button class="btn">Publish update ↗</button></div></form></section>'''
    else:
        b+='<section class="card pad"><b>Your perspective belongs in the conversation.</b><p class="muted">Join the network to publish updates and connect with aviation professionals.</p><a class="btn" href="/register">Join Work Shop</a></section>'
    b+='''{% if request.args.get('q') or request.args.get('category') %}<p class="muted">Filtered feed · <a href="/">Clear filters</a></p>{% endif %}{% for p in posts %}<article class="card post" id="post-{{ p.id }}"><div class="posthead"><div class="avatar">{{ p.name[0] }}</div><div class="who"><strong><a href="/people/{{ p.user_id }}" class="profile-link">{{ p.name }}</a> {% if p.account_type == 'student' %}<span class="identity-badge" title="Student">🎓 Student</span>{% elif p.account_type == 'fresh_graduate' %}<span class="identity-badge" title="Fresh graduate">🎓 Fresh Graduate</span>{% elif p.account_type == 'professional' and p.license_status == 'approved' %}<span class="identity-badge" title="License approved">🔧 Licensed Professional</span>{% elif p.account_type == 'professional' and p.license_status == 'pending' %}<span class="identity-badge" title="License pending review">⏳ License Pending</span>{% endif %}</strong><small>{% if p.account_type != 'professional' or p.license_status == 'approved' %}{{ p.title }}{% endif %}{% if p.company %} · {{ p.company }}{% endif %} · {{ p.created_at }}</small></div><span class="muted">•••</span></div><span class="pill">{{ p.category }}</span><p class="content">{{ p.content }}</p><div class="postmeta"><span>♥ {{ p.like_count }} likes · ↗ {{ p.share_count }} shares</span><span>{{ p.comment_count }} comments</span></div><div class="actions">{% if me %}<form method="post" action="/like/{{ p.id }}"><button class="{{ 'active' if p.liked_by_me else '' }}">{{ '♥ Liked' if p.liked_by_me else '♡ Like' }}</button></form><form method="post" action="/share/{{ p.id }}"><button>↗ Share to profile</button></form>{% else %}<a href="/login">♡ Like</a><a href="/login">↗ Share</a>{% endif %}<button onclick="document.getElementById('c{{ p.id }}').focus()">▤ Comment</button></div>{% for cm in comments_by_post[p.id] %}<div class="posted-comment"><div class="comment-avatar">{{ cm.name[0] }}</div><div class="posted-comment-body"><strong><a href="/people/{{ cm.user_id }}" class="profile-link">{{ cm.name }}</a> {% if cm.account_type == 'student' %}<span class="identity-badge" title="Student">🎓 Student</span>{% elif cm.account_type == 'fresh_graduate' %}<span class="identity-badge" title="Fresh graduate">🎓 Fresh Graduate</span>{% elif cm.account_type == 'professional' and cm.license_status == 'approved' %}<span class="identity-badge" title="License approved">🔧 Licensed Professional</span>{% elif cm.account_type == 'professional' and cm.license_status == 'pending' %}<span class="identity-badge" title="License pending review">⏳ License Pending</span>{% endif %}</strong><p>{{ cm.content }}</p><small>{{ cm.created_at }}</small></div></div>{% endfor %}<div class="comment">{% if me %}<form style="display:flex;gap:8px;width:100%" method="post" action="/comment/{{ p.id }}"><input id="c{{ p.id }}" name="content" placeholder="Add to the conversation…" required maxlength="1000"><button>➤</button></form>{% else %}<span class="muted"><a href="/login">Sign in</a> to join the conversation.</span>{% endif %}</div></article>{% else %}<section class="card pad">No updates found. <a href="/">Clear filters</a></section>{% endfor %}</section><aside class="col rightcol"><section class="card brief"><div class="smallcap" style="color:#7be0e8">AVIATION BRIEFING</div><h3>Better connections.<br>Stronger aviation.</h3><p>A shared space for the people, ideas, and expertise that keep aviation moving forward.</p><small>COMMUNITY · KNOWLEDGE · OPPORTUNITY</small></section><section class="card pad"><div class="smallcap">PEOPLE TO KNOW</div>{% for p in people %}<div class="person"><div class="avatar">{{ p.name[0] }}</div><div><strong><a href="/people/{{ p.id }}" class="profile-link">{{ p.name }}</a> {% if p.account_type == 'student' %}<span class="identity-badge" title="Student">🎓 Student</span>{% elif p.account_type == 'fresh_graduate' %}<span class="identity-badge" title="Fresh graduate">🎓 Fresh Graduate</span>{% elif p.account_type == 'professional' and p.license_status == 'approved' %}<span class="identity-badge" title="License approved">🔧 Licensed Professional</span>{% elif p.account_type == 'professional' and p.license_status == 'pending' %}<span class="identity-badge" title="License pending review">⏳ License Pending</span>{% endif %}</strong><small>{% if p.account_type != 'professional' or p.license_status == 'approved' %}{{ p.title }}{% endif %}</small></div></div>{% endfor %}<a class="people-link" href="/people">Explore the directory →</a></section><section class="card pad"><h3 style="font:700 17px Manrope">Altitude is better when we rise together.</h3><p class="muted">Build your network. Exchange knowledge. Help aviation go further.</p><a class="people-link" href="/register">Be part of it ↗</a></section></aside></div></div>'''
    return page(render_template_string(b,posts=posts,people=people,cats=cats,comments_by_post=comments_by_post,me=getdb().execute('SELECT * FROM users WHERE id=?',(session.get('uid'),)).fetchone() if session.get('uid') else None), 'Work Shop — AMT Professional Platform')

@app.route('/register',methods=['GET','POST'])
def register():
    if request.method=='POST':
        f=request.form; n=f.get('name','').strip(); e=f.get('email','').strip().lower(); p=f.get('password',''); t=f.get('title','').strip()[:120]
        account_type=f.get('account_type','student')
        student_number=f.get('student_number','').strip()[:100]
        license_number=f.get('license_number','').strip()[:100]
        license_file=request.files.get('license_image')
        valid_type=account_type in ('student','fresh_graduate','professional')
        valid_identity=(bool(student_number) if account_type in ('student','fresh_graduate') else bool(license_number and license_file and license_file.filename))
        ext=secure_filename(license_file.filename or '').rsplit('.',1)[-1].lower() if license_file and license_file.filename else ''
        if not n or not e or len(p)<8 or not valid_type or not valid_identity:
            flash('Complete the required fields. Licensed professionals must provide a license number and license image.','error')
        elif account_type=='professional' and (ext not in ALLOWED_LICENSE_EXTENSIONS or not valid_image_upload(license_file,ext)):
            flash('Upload a valid PNG, JPG, JPEG, or WEBP license image.','error')
        else:
            stored_image=''
            try:
                if account_type=='professional':
                    stored_image=uuid.uuid4().hex+'.'+ext
                    license_file.save(os.path.join(UPLOAD_DIR,stored_image))
                status='pending' if account_type=='professional' else 'not_required'
                getdb().execute('INSERT INTO users(name,email,password_hash,role,title,account_type,student_number,license_number,license_image,license_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(n,e,generate_password_hash(p),'member',t or 'Aviation Member',account_type,student_number if account_type in ('student','fresh_graduate') else '',license_number if account_type=='professional' else '',stored_image,status,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                getdb().commit();flash('Account created. Your license submission is pending admin review.' if account_type=='professional' else 'Account created. Please sign in.');return redirect('/login')
            except DB_INTEGRITY_ERROR:
                if stored_image:
                    try: os.remove(os.path.join(UPLOAD_DIR,stored_image))
                    except OSError: pass
                flash('That email is already registered.','error')
    body='''<div class="auth"><section class="authart"><div class="eyebrow">YOUR CAREER, CLEARED FOR TAKEOFF</div><h1>Find your<br>flight path.</h1><p>Meet AMT students, fresh graduates, and licensed professionals.</p><div style="font-size:90px;color:#7be0e8;margin-top:50px">✈</div></section><section class="card authform"><h2>Join the network</h2><p class="muted">Create your aviation community profile.</p><form class="form" method="post" enctype="multipart/form-data"><label>Full name<input name="name" required maxlength="100"></label><label>Email address<input type="email" name="email" required></label><label>Account type<select id="account_type" name="account_type" required onchange="toggleIdentityFields()"><option value="student">🎓 Student</option><option value="fresh_graduate">🎓 Fresh graduate</option><option value="professional">🔧 Licensed professional</option></select></label><div id="student_fields"><label>Student ID <span class="required-star">*</span><input name="student_number" id="student_number" maxlength="100" placeholder="Enter your student ID"></label></div><div id="professional_fields" hidden><label>License number <span class="required-star">*</span><input name="license_number" id="license_number" maxlength="100" placeholder="Enter your license number"></label><label>License image <span class="required-star">*</span><input type="file" name="license_image" id="license_image" accept="image/png,image/jpeg,image/webp"><small class="muted">PNG, JPG, JPEG, or WEBP; maximum 5 MB. Your upload is private and reviewed by an admin.</small></label></div><label>Title<input name="title" maxlength="120" placeholder="e.g. AMT Student or Aircraft Maintenance Technician"></label><label>Password<input type="password" name="password" minlength="8" required placeholder="At least 8 characters"></label><button class="btn">Create account ↗</button></form><p class="muted">Already a member? <a href="/login">Sign in</a></p></section></div><script>function toggleIdentityFields(){const type=document.getElementById('account_type').value;const student=type==='student'||type==='fresh_graduate';document.getElementById('student_fields').hidden=!student;document.getElementById('professional_fields').hidden=student;document.getElementById('student_number').required=student;document.getElementById('license_number').required=!student;document.getElementById('license_image').required=!student;}toggleIdentityFields();</script>'''
    return page(body,'Join Work Shop')
@app.route('/login',methods=['GET','POST'])
def login():
    if request.method=='POST':
        u=getdb().execute('SELECT * FROM users WHERE email=?',(request.form.get('email','').strip().lower(),)).fetchone()
        if u and check_password_hash(u['password_hash'],request.form.get('password','')):
            session.clear();session['uid']=u['id'];
            now=datetime.now().strftime('%Y-%m-%d %H:%M:%S'); c=getdb()
            for sec in ('feed','people','jobs','forum'): c.execute('INSERT INTO user_section_reads(user_id,section,last_seen) VALUES(?,?,?) ON CONFLICT(user_id,section) DO NOTHING',(u['id'],sec,now))
            c.commit(); return redirect(request.args.get('next') or '/')
        flash('Email or password is incorrect.','error')
    body='''<div class="auth"><section class="authart"><div class="eyebrow">THE AVIATION PROFESSIONAL NETWORK</div><h1>Welcome<br>aboard.</h1><p>Your next connection could change your flight path.</p><div style="font-size:90px;color:#7be0e8;margin-top:45px">✈</div></section><section class="card authform"><h2>Sign in</h2><p class="muted">Continue to your aviation community.</p><form class="form" method="post"><label>Email<input type="email" name="email" required></label><label>Password<input type="password" name="password" required></label><button class="btn">Sign in ↗</button></form><p class="muted"><a href="/forgot-password">Forgot password?</a></p><p class="muted">New here? <a href="/register">Create an account</a></p></section></div>'''
    return page(body,'Sign in — Work Shop')


def send_password_reset_email(recipient, code):
    host=os.environ.get('SMTP_HOST','').strip()
    username=os.environ.get('SMTP_USERNAME','').strip()
    password=os.environ.get('SMTP_PASSWORD','')
    sender=os.environ.get('SMTP_FROM_EMAIL',username).strip()
    if not host or not sender:
        raise RuntimeError('SMTP_HOST and SMTP_FROM_EMAIL (or SMTP_USERNAME) must be configured.')
    msg=EmailMessage()
    msg['Subject']='Your Work Shop password reset code'
    msg['From']=sender
    msg['To']=recipient
    msg.set_content(f'''Hello,\n\nWe received a request to reset your Work Shop password.\n\nYour verification code is: {code}\n\nThis code expires in 10 minutes and can only be used once. If you did not request this, you can ignore this email.\n\nWork Shop AMT''')
    port=int(os.environ.get('SMTP_PORT','587'))
    if os.environ.get('SMTP_USE_SSL','0')=='1' or port==465:
        with smtplib.SMTP_SSL(host,port,timeout=20) as server:
            if username: server.login(username,password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host,port,timeout=20) as server:
            server.ehlo()
            if os.environ.get('SMTP_USE_TLS','1')=='1': server.starttls(); server.ehlo()
            if username: server.login(username,password)
            server.send_message(msg)

@app.route('/forgot-password',methods=['GET','POST'])
def forgot_password():
    if request.method=='POST':
        email=request.form.get('email','').strip().lower()
        now=datetime.now(timezone.utc)
        user=getdb().execute('SELECT id FROM users WHERE email=?',(email,)).fetchone() if email else None
        # Keep responses identical for known and unknown addresses.
        if user:
            recent=getdb().execute('SELECT created_at FROM password_reset_codes WHERE email=?',(email,)).fetchone()
            if recent:
                try: last=datetime.fromisoformat(recent['created_at'])
                except (TypeError,ValueError): last=now-timedelta(minutes=2)
                if (now-last).total_seconds()<60:
                    flash('If an account exists for that email, a verification code will be sent. Please wait before requesting another code.')
                    return redirect(url_for('reset_password',email=email))
            code=f'{secrets.randbelow(1000000):06d}'
            expires=(now+timedelta(minutes=10)).isoformat()
            created=now.isoformat()
            getdb().execute('DELETE FROM password_reset_codes WHERE email=?',(email,))
            getdb().execute('INSERT INTO password_reset_codes(email,code_hash,expires_at,created_at,attempts) VALUES(?,?,?,?,0)',(email,hashlib.sha256(code.encode()).hexdigest(),expires,created))
            getdb().commit()
            try:
                send_password_reset_email(email,code)
            except Exception:
                app.logger.exception('Unable to send password reset email')
                getdb().execute('DELETE FROM password_reset_codes WHERE email=?',(email,));getdb().commit()
        flash('If an account exists for that email, a verification code will be sent. Check your inbox and spam folder.')
        return redirect(url_for('reset_password',email=email))
    body='''<div class="auth"><section class="authart"><div class="eyebrow">ACCOUNT RECOVERY</div><h1>Back on<br>course.</h1><p>We'll email you a one-time verification code to securely reset your password.</p><div style="font-size:90px;color:#7be0e8;margin-top:45px">✉</div></section><section class="card authform"><h2>Forgot password?</h2><p class="muted">Enter the email address associated with your Work Shop account.</p><form class="form" method="post"><label>Email address<input type="email" name="email" required autocomplete="email"></label><button class="btn">Send verification code ↗</button></form><p class="muted"><a href="/login">← Back to sign in</a></p></section></div>'''
    return page(body,'Forgot password — Work Shop')

@app.route('/reset-password',methods=['GET','POST'])
def reset_password():
    email=request.values.get('email','').strip().lower()
    if request.method=='POST':
        code=request.form.get('code','').strip()
        password=request.form.get('password','')
        confirm=request.form.get('confirm_password','')
        row=getdb().execute('SELECT * FROM password_reset_codes WHERE email=?',(email,)).fetchone() if email else None
        now=datetime.now(timezone.utc)
        valid=False
        if row:
            try: expires=datetime.fromisoformat(row['expires_at'])
            except (TypeError,ValueError): expires=now-timedelta(seconds=1)
            valid=expires>now and int(row['attempts'])<5 and hmac.compare_digest(row['code_hash'],hashlib.sha256(code.encode()).hexdigest())
        if not valid:
            if row:
                getdb().execute('UPDATE password_reset_codes SET attempts=attempts+1 WHERE email=?',(email,));getdb().commit()
            flash('The verification code is invalid or expired. Request a new code and try again.','error')
        elif len(password)<8:
            flash('Your new password must be at least 8 characters.','error')
        elif password!=confirm:
            flash('The password confirmation does not match.','error')
        else:
            getdb().execute('UPDATE users SET password_hash=? WHERE email=?',(generate_password_hash(password),email))
            getdb().execute('DELETE FROM password_reset_codes WHERE email=?',(email,))
            getdb().commit()
            flash('Your password has been changed. You can now sign in.')
            return redirect('/login')
    body='''<div class="auth"><section class="authart"><div class="eyebrow">SECURE PASSWORD RESET</div><h1>Verify it's<br>you.</h1><p>Enter the six-digit code sent to your email, then choose a new password.</p><div style="font-size:90px;color:#7be0e8;margin-top:45px">✓</div></section><section class="card authform"><h2>Reset password</h2><p class="muted">The verification code expires after 10 minutes.</p><form class="form" method="post"><input type="hidden" name="email" value="{{ email }}"><label>Six-digit verification code<input name="code" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" required autocomplete="one-time-code"></label><label>New password<input type="password" name="password" minlength="8" required autocomplete="new-password"></label><label>Confirm new password<input type="password" name="confirm_password" minlength="8" required autocomplete="new-password"></label><button class="btn">Change password ↗</button></form><p class="muted"><a href="/forgot-password">Request another code</a> · <a href="/login">Sign in</a></p></section></div>'''
    return page(render_template_string(body,email=email),'Reset password — Work Shop')
@app.route('/logout')
def logout():session.clear();return redirect('/')
@app.route('/post',methods=['POST'])
@signed
def create_post():
    c=request.form.get('content','').strip();cat=request.form.get('category','Industry Update');allowed=['Industry Update','Safety & Operations','Maintenance & Engineering','Careers & Training','Technology']
    if not c:flash('Write something before publishing.','error')
    elif len(c)>3000:flash('Posts must be 3,000 characters or fewer.','error')
    else:getdb().execute('INSERT INTO posts(user_id,content,category,status,created_at) VALUES(?,?,?,?,?)',(session['uid'],c,cat if cat in allowed else allowed[0],'published',datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit();flash('Your update has been published.')
    return redirect('/')
@app.route('/comment/<int:pid>',methods=['POST'])
@signed
def comment(pid):
    c=request.form.get('content','').strip()
    if c and getdb().execute("SELECT id FROM posts WHERE id=? AND status='published'",(pid,)).fetchone():getdb().execute('INSERT INTO comments(post_id,user_id,content,created_at) VALUES(?,?,?,?)',(pid,session['uid'],c[:1000],datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit()
    return redirect('/')
@app.route('/people')
def people():
    mark_section_seen('people')
    q=request.args.get('q','').strip();sql="SELECT * FROM users WHERE role='member'";args=[]
    if q:sql+=' AND (name LIKE ? OR title LIKE ? OR company LIKE ? OR location LIKE ?)';args=[f'%{q}%']*4
    folks=getdb().execute(sql+' ORDER BY name',args).fetchall()
    b='''<section class="banner"><div class="eyebrow">THE PEOPLE BEHIND THE INDUSTRY</div><h1>Meet your <em>aviation network.</em></h1><p>Discover pilots, engineers, operators, and aviation professionals.</p></section><div class="directory"><form class="directory-search"><input name="q" value="{{ q }}" placeholder="Search name, role, company, or location"><button class="btn">Search</button></form><div class="members">{% for p in folks %}<article class="card member"><div class="cover"></div><div class="member-body"><div class="avatar large">{{ p.name[0] }}</div><h3><a href="/people/{{ p.id }}" class="profile-link">{{ p.name }}</a> {% if p.account_type == 'student' %}<span class="identity-badge">🎓 Student</span>{% elif p.account_type == 'fresh_graduate' %}<span class="identity-badge">🎓 Fresh Graduate</span>{% elif p.account_type == 'professional' and p.license_status == 'approved' %}<span class="identity-badge">🔧 Licensed Professional</span>{% elif p.account_type == 'professional' and p.license_status == 'pending' %}<span class="identity-badge">⏳ License Pending</span>{% endif %}</h3><p>{% if p.account_type != 'professional' or p.license_status == 'approved' %}<b>{{ p.title }}</b>{% endif %}<br>{{ p.company }}<br>⌖ {{ p.location }}</p><p>{{ p.bio }}</p><a class="btn full" href="/people/{{ p.id }}" style="margin-bottom:8px">View profile ↗</a>{% if me and me.id != p.id %}{% set relation=connection_state(me.id,p.id) %}{% if relation == 'connected' %}<span class="tag full">✓ Connected</span>{% elif relation == 'pending_out' %}<span class="tag full">Connection invite sent</span>{% elif relation == 'pending_in' %}<a class="btn full" href="/notifications">Respond to request</a>{% else %}<form method="post" action="/connect/{{ p.id }}"><button class="btn full">＋ Connect</button></form>{% endif %}{% elif not me %}<a class="btn full" href="/login">Sign in to connect</a>{% endif %}</div></article>{% else %}<p>No members match your search.</p>{% endfor %}</div></div>'''
    return page(render_template_string(b,folks=folks,q=q,me=getdb().execute('SELECT * FROM users WHERE id=?',(session.get('uid'),)).fetchone() if session.get('uid') else None),'People — Work Shop')
@app.route('/people/<int:uid>')
def public_profile(uid):
    user=getdb().execute("SELECT id,name,title,company,location,bio,account_type,resume,license_status,created_at FROM users WHERE id=?",(uid,)).fetchone()
    if not user:
        abort(404)
    posts=getdb().execute("SELECT id,content,category,created_at FROM posts WHERE user_id=? AND status='published' ORDER BY id DESC LIMIT 10",(uid,)).fetchall()
    shared_posts=getdb().execute("SELECT p.id,p.content,p.category,p.created_at,s.created_at AS shared_at,u.name AS author_name,u.id AS author_id FROM post_shares s JOIN posts p ON p.id=s.post_id JOIN users u ON u.id=p.user_id WHERE s.user_id=? AND p.status='published' ORDER BY s.id DESC LIMIT 20",(uid,)).fetchall()
    connection_count=getdb().execute("SELECT COUNT(*) AS total FROM connections WHERE status='accepted' AND (requester_id=? OR addressee_id=?)",(uid,uid)).fetchone()['total']
    mutual_count=0; mutual_people=[]
    if session.get('uid') and session['uid']!=uid:
        mutual_people=getdb().execute("SELECT DISTINCT u.id,u.name FROM users u JOIN connections a ON a.status='accepted' AND ((a.requester_id=? AND a.addressee_id=u.id) OR (a.addressee_id=? AND a.requester_id=u.id)) JOIN connections b ON b.status='accepted' AND ((b.requester_id=? AND b.addressee_id=u.id) OR (b.addressee_id=? AND b.requester_id=u.id)) WHERE u.id NOT IN (?,?) ORDER BY u.name LIMIT 20",(uid,uid,session['uid'],session['uid'],uid,session['uid'])).fetchall()
        mutual_count=len(mutual_people)
    b='''<div class="directory profile-page"><a href="/people" class="people-link">← Back to people directory</a><div class="profile-layout"><section class="card"><div class="cover profile-cover"></div><div class="profile-main"><div class="avatar profile-avatar">{{ u.name[0] }}</div><h1>{{ u.name }} {% if u.account_type == 'student' %}<span class="identity-badge">🎓 Student</span>{% elif u.account_type == 'fresh_graduate' %}<span class="identity-badge">🎓 Fresh Graduate</span>{% elif u.account_type == 'professional' and u.license_status == 'approved' %}<span class="identity-badge">🔧 Licensed Professional</span>{% elif u.account_type == 'professional' and u.license_status == 'pending' %}<span class="identity-badge">⏳ License Pending</span>{% endif %}</h1>{% if u.account_type != 'professional' or u.license_status == 'approved' %}<p class="profile-title">{{ u.title or 'Aviation community member' }}</p>{% endif %}{% if u.account_type == 'professional' %}<p class="muted">License review: {{ u.license_status|replace('_',' ')|title }}</p>{% endif %}<p class="muted"><b>{{ connection_count }} connections</b>{% if me and me.id != u.id %} · <b>{{ mutual_count }} mutual connections</b>{% endif %}</p>{% if mutual_people %}<p class="muted">Mutual connections: {% for person in mutual_people %}<a href="/people/{{ person.id }}" class="profile-link">{{ person.name }}</a>{% if not loop.last %}, {% endif %}{% endfor %}</p>{% endif %}<p class="muted">{% if u.company %}{{ u.company }}{% endif %}{% if u.company and u.location %} · {% endif %}{% if u.location %}{{ u.location }}{% endif %}</p>{% if u.bio %}<section class="profile-section"><h2>About</h2><p class="profile-text">{{ u.bio }}</p></section>{% endif %}{% if u.resume %}<section class="profile-section"><h2>Resume / CV</h2><p class="profile-text">{{ u.resume }}</p></section>{% endif %}<section class="profile-section"><h2>Recent updates</h2>{% for post in posts %}<article class="profile-post"><span class="tag">{{ post.category }}</span><p class="profile-text">{{ post.content }}</p><small class="muted">{{ post.created_at }}</small></article>{% else %}<p class="muted">No published updates yet.</p>{% endfor %}</section><section class="profile-section" id="shared-posts"><h2>Shared posts</h2>{% for post in shared_posts %}<article class="profile-post"><small class="muted">Shared {{ post.shared_at }} · Originally posted by <a href="/people/{{ post.author_id }}">{{ post.author_name }}</a></small><span class="tag">{{ post.category }}</span><p class="profile-text">{{ post.content }}</p><a class="people-link" href="/#post-{{ post.id }}">View original post →</a>{% if me and me.id == u.id %}<form method="post" action="/unshare/{{ post.id }}" style="margin-top:10px"><button class="tablebtn danger" onclick="return confirm('Remove this shared post from your profile?')">Remove shared post</button></form>{% endif %}</article>{% else %}<p class="muted">No shared posts yet.</p>{% endfor %}</section></div></section><aside class="card pad profile-sidebar"><div class="smallcap">AVIATION PROFILE</div><p><b>Member type</b><br>{% if u.account_type == 'student' %}Student{% elif u.account_type == 'fresh_graduate' %}Fresh graduate{% elif u.account_type == 'professional' and u.license_status == 'approved' %}Licensed professional{% else %}License pending or not approved{% endif %}</p>{% if u.company %}<p><b>Company / School</b><br>{{ u.company }}</p>{% endif %}{% if u.location %}<p><b>Location</b><br>{{ u.location }}</p>{% endif %}<p><b>Joined</b><br>{{ u.created_at }}</p>{% if me and me.id != u.id %}{% set relation=connection_state(me.id,u.id) %}{% if relation == 'connected' %}<span class="tag full">✓ Connected</span>{% elif relation == 'pending_out' %}<span class="tag full">Request pending</span>{% elif relation == 'pending_in' %}<a class="btn full" href="/notifications">Respond to request</a>{% else %}<form method="post" action="/connect/{{ u.id }}"><button class="btn full">＋ Connect</button></form>{% endif %}{% elif not me %}<a class="btn full" href="/login?next=/people/{{ u.id }}">Sign in to connect</a>{% endif %}</aside></div></div>'''
    return page(render_template_string(b,u=user,posts=posts,shared_posts=shared_posts,connection_count=connection_count,mutual_count=mutual_count,mutual_people=mutual_people),'{{NAME}} — Work Shop'.replace('{{NAME}}',user['name']))

@app.route('/connect/<int:uid>',methods=['POST'])
@signed
def connect(uid):
    if uid!=session['uid'] and getdb().execute("SELECT id FROM users WHERE id=? AND role='member'",(uid,)).fetchone():
        try:
            c=getdb(); c.execute('INSERT INTO connections(requester_id,addressee_id,status) VALUES(?,?,?)',(session['uid'],uid,'pending'))
            actor=c.execute('SELECT name FROM users WHERE id=?',(session['uid'],)).fetchone()
            c.execute('INSERT INTO notifications(recipient_id,actor_id,kind,message,target_url,created_at) VALUES(?,?,?,?,?,?)',(uid,session['uid'],'connection',f"{actor['name']} sent you a connection request.",'/notifications',datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            c.commit();flash('Connection request sent.')
        except DB_INTEGRITY_ERROR:flash('You have already requested to connect.','error')
    return redirect('/people')
@app.route('/connections/<int:cid>/<action>',methods=['POST'])
@signed
def respond_connection(cid,action):
    if action not in ('accept','decline'): abort(404)
    c=getdb(); req=c.execute("SELECT * FROM connections WHERE id=? AND addressee_id=? AND status='pending'",(cid,session['uid'])).fetchone()
    if not req: abort(404)
    if action=='accept':
        c.execute("UPDATE connections SET status='accepted' WHERE id=?",(cid,))
        actor=c.execute('SELECT name FROM users WHERE id=?',(session['uid'],)).fetchone()
        c.execute('INSERT INTO notifications(recipient_id,actor_id,kind,message,target_url,created_at) VALUES(?,?,?,?,?,?)',(req['requester_id'],session['uid'],'connection_accepted',f"{actor['name']} accepted your connection request.",f"/people/{session['uid']}",datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        flash('Connection request accepted.')
    else:
        c.execute("UPDATE connections SET status='declined' WHERE id=?",(cid,)); flash('Connection request declined.')
    c.commit(); return redirect('/notifications')

@app.route('/profile')
@signed
def profile():
    u=getdb().execute('SELECT * FROM users WHERE id=?',(session['uid'],)).fetchone()
    shared_posts=getdb().execute("SELECT p.id,p.content,p.category,p.created_at,s.created_at AS shared_at,u.name AS author_name,u.id AS author_id FROM post_shares s JOIN posts p ON p.id=s.post_id JOIN users u ON u.id=p.user_id WHERE s.user_id=? AND p.status='published' ORDER BY s.id DESC LIMIT 20",(session['uid'],)).fetchall()
    own_connection_count=getdb().execute("SELECT COUNT(*) AS total FROM connections WHERE status='accepted' AND (requester_id=? OR addressee_id=?)",(session['uid'],session['uid'])).fetchone()['total']
    b='''<div class="auth"><section class="card authform"><div class="eyebrow" style="color:#718699">YOUR AVIATION PROFILE</div><h2>Profile settings</h2><p class="muted"><b>{{ own_connection_count }} connections</b> · Your title appears on your profile. Licensed professional accounts require an image of the license for admin review.</p><form class="form" method="post" action="/profile" enctype="multipart/form-data"><label>Full name<input name="name" value="{{ u.name }}" required maxlength="100"></label><label>Account type<select name="account_type" id="profile_account_type" onchange="toggleProfileFields()"><option value="student" {% if u.account_type == 'student' %}selected{% endif %}>🎓 Student</option><option value="fresh_graduate" {% if u.account_type == 'fresh_graduate' %}selected{% endif %}>🎓 Fresh graduate</option><option value="professional" {% if u.account_type == 'professional' %}selected{% endif %}>🔧 Licensed professional</option></select></label><div id="profile_student_fields"><label>Student ID<input name="student_number" value="{{ u.student_number or '' }}" maxlength="100"></label></div><div id="profile_professional_fields" hidden><label>License number<input name="license_number" value="{{ u.license_number or '' }}" maxlength="100"></label><label>License image {% if u.license_image %}(upload a new image to replace current submission){% else %}(required){% endif %}<input type="file" name="license_image" id="profile_license_image" accept="image/png,image/jpeg,image/webp"><small class="muted">PNG, JPG, JPEG, or WEBP; maximum 5 MB. The image is private and only available to admins for review.</small></label>{% if u.license_image %}<p class="muted">Review status: <b>{{ u.license_status|replace('_',' ')|title }}</b></p>{% endif %}</div><label>Title<input name="title" value="{{ u.title or '' }}" maxlength="120" placeholder="e.g. Fresh Graduate, Aircraft Maintenance Technician"></label><label>Company / School<input name="company" value="{{ u.company or '' }}" maxlength="120"></label><label>Location<input name="location" value="{{ u.location or '' }}" maxlength="120"></label><label>About you<textarea name="bio" rows="4" maxlength="1000">{{ u.bio or '' }}</textarea></label><label>Resume / CV<textarea name="resume" rows="8" maxlength="10000" placeholder="Optional: paste your resume here, including education, experience, technical skills, certifications, and contact details you want to share.">{{ u.resume or '' }}</textarea></label><small class="muted">Resume is optional. Avoid including sensitive personal information you do not want visible in your profile.</small><button class="btn">Save profile ↗</button></form></section><section class="card mini"><div class="cover"></div><div class="avatar large">{{ u.name[0] }}</div><h3>{{ u.name }} {% if u.account_type == 'student' %}<span class="identity-badge">🎓 Student</span>{% elif u.account_type == 'fresh_graduate' %}<span class="identity-badge">🎓 Fresh Graduate</span>{% elif u.account_type == 'professional' and u.license_status == 'approved' %}<span class="identity-badge">🔧 Licensed Professional</span>{% elif u.account_type == 'professional' and u.license_status == 'pending' %}<span class="identity-badge">⏳ License Pending</span>{% endif %}</h3><p>{% if u.account_type != 'professional' or u.license_status == 'approved' %}{{ u.title }}{% endif %}<br>{% if u.account_type in ('student','fresh_graduate') and u.student_number %}Student ID: {{ u.student_number }}<br>{% elif u.license_number %}License No.: {{ u.license_number }} · {{ u.license_status|replace('_',' ')|title }}<br>{% endif %}{{ u.company }}<br>{{ u.location }}</p><p>{{ u.bio }}</p>{% if u.resume %}<div style="text-align:left;padding:15px"><b>Resume / CV</b><p style="white-space:pre-wrap;line-height:1.7">{{ u.resume }}</p></div>{% endif %}</section></div><section class="directory card pad" id="shared-posts"><h2 style="font:700 18px Manrope">Posts I've shared</h2>{% for post in shared_posts %}<article class="profile-post"><small class="muted">Shared {{ post.shared_at }} · Originally posted by <a href="/people/{{ post.author_id }}">{{ post.author_name }}</a></small><span class="tag">{{ post.category }}</span><p class="profile-text">{{ post.content }}</p><a class="people-link" href="/#post-{{ post.id }}">View original post →</a><form method="post" action="/unshare/{{ post.id }}" style="margin-top:10px"><button class="tablebtn danger" onclick="return confirm('Remove this shared post from your profile?')">Remove shared post</button></form></article>{% else %}<p class="muted">You haven't shared any posts yet.</p>{% endfor %}</section><script>function toggleProfileFields(){const type=document.getElementById('profile_account_type').value;const student=type==='student'||type==='fresh_graduate';document.getElementById('profile_student_fields').hidden=!student;document.getElementById('profile_professional_fields').hidden=student;document.getElementById('profile_license_image').required=!student&&!{{ 'true' if u.license_image else 'false' }};}toggleProfileFields();</script>'''
    return page(render_template_string(b,u=u,shared_posts=shared_posts,own_connection_count=own_connection_count),'My profile — Work Shop')
@app.route('/profile',methods=['POST'])
@signed
def profile_update():
    f=request.form; account_type=f.get('account_type','student')
    if account_type not in ('student','fresh_graduate','professional'): abort(400)
    student_number=f.get('student_number','').strip()[:100]
    license_number=f.get('license_number','').strip()[:100]
    license_file=request.files.get('license_image')
    current=getdb().execute('SELECT * FROM users WHERE id=?',(session['uid'],)).fetchone()
    stored_image=current['license_image'] or ''
    status=current['license_status'] or 'not_required'
    if account_type in ('student','fresh_graduate') and not student_number:
        flash('Please enter your student ID.','error'); return redirect('/profile')
    if account_type=='professional' and not license_number:
        flash('Please enter your license number.','error'); return redirect('/profile')
    if account_type=='professional' and license_number != (current['license_number'] or '') and not (license_file and license_file.filename):
        flash('Upload a new license image when changing your license number.','error'); return redirect('/profile')
    if account_type=='professional' and license_file and license_file.filename:
        ext=secure_filename(license_file.filename).rsplit('.',1)[-1].lower() if '.' in license_file.filename else ''
        if ext not in ALLOWED_LICENSE_EXTENSIONS or not valid_image_upload(license_file,ext):
            flash('Upload a valid PNG, JPG, JPEG, or WEBP license image.','error'); return redirect('/profile')
        new_image=uuid.uuid4().hex+'.'+ext
        license_file.save(os.path.join(UPLOAD_DIR,new_image))
        if stored_image:
            try: os.remove(os.path.join(UPLOAD_DIR,stored_image))
            except OSError: pass
        stored_image=new_image; status='pending'
    if account_type=='professional' and not stored_image:
        flash('Please upload an image of your license.','error'); return redirect('/profile')
    if account_type!='professional':
        if stored_image:
            try: os.remove(os.path.join(UPLOAD_DIR,stored_image))
            except OSError: pass
        license_number=''; stored_image=''; status='not_required'
    getdb().execute('UPDATE users SET name=?,title=?,company=?,location=?,bio=?,account_type=?,student_number=?,license_number=?,license_image=?,license_status=?,profession=?,resume=? WHERE id=?',(f.get('name','').strip()[:100],f.get('title','').strip()[:120],f.get('company','').strip()[:120],f.get('location','').strip()[:120],f.get('bio','').strip()[:1000],account_type,student_number if account_type in ('student','fresh_graduate') else '',license_number,stored_image,status,'',f.get('resume','').strip()[:10000],session['uid']))
    getdb().commit();flash('Profile updated. License review status: pending.' if account_type=='professional' and status=='pending' else 'Profile updated.');return redirect('/profile')
@app.route('/jobs')
def jobs():
    mark_section_seen('jobs')
    q=request.args.get('q','').strip()
    sql="SELECT j.*,u.name AS author FROM jobs j LEFT JOIN users u ON u.id=j.created_by WHERE j.status='published'";args=[]
    if q: sql+=" AND (j.title LIKE ? OR j.company LIKE ? OR j.location LIKE ? OR j.description LIKE ?)";args=[f'%{q}%']*4
    listings=getdb().execute(sql+' ORDER BY j.id DESC',args).fetchall()
    body='''<section class="banner"><div class="eyebrow">AMT CAREER OPPORTUNITIES</div><h1>Find your next <em>aviation role.</em></h1><p>Explore aircraft maintenance and aviation support opportunities in one place.</p></section><div class="directory"><form class="directory-search"><input name="q" value="{{ q }}" placeholder="Search role, employer, or location"><button class="btn">Search jobs</button></form>{% if me and me.role=='admin' %}<section class="card formcard"><h2>Publish a job listing</h2><form method="post" action="/jobs/create"><label>Job title<input name="title" required maxlength="120"></label><label>Company<input name="company" required maxlength="120"></label><label>Location<input name="location" maxlength="120" placeholder="City / province or remote"></label><label>Employment type<select name="job_type"><option>Full-time</option><option>Part-time</option><option>Contract</option><option>Internship</option></select></label><label>Description<textarea name="description" rows="4" required maxlength="4000"></textarea></label><label>Qualifications<textarea name="qualifications" rows="3" maxlength="3000"></textarea></label><label>Application email<input name="application_email" type="email"></label><button class="btn">Publish job ↗</button></form></section>{% endif %}<div class="itemlist">{% for j in listings %}<article class="card itemcard"><span class="tag">{{ j.job_type }}</span><h3>{{ j.title }}</h3><b>{{ j.company }}</b><div class="itemmeta">⌖ {{ j.location or 'Location not specified' }} · Posted {{ j.created_at }}</div><p>{{ j.description }}</p>{% if j.qualifications %}<p><b>Qualifications</b><br>{{ j.qualifications }}</p>{% endif %}{% if j.application_email %}<a class="btn" href="mailto:{{ j.application_email }}?subject=Application%20for%20{{ j.title|urlencode }}">Apply by email ↗</a>{% elif me %}<form method="post" action="/jobs/{{ j.id }}/apply"><label>Application note (optional)<textarea name="message" rows="2" maxlength="1000" placeholder="Briefly introduce yourself"></textarea></label><button class="btn">Submit interest</button></form>{% else %}<a class="btn" href="/login">Sign in to apply</a>{% endif %}</article>{% else %}<section class="card pad">No matching jobs found. Try a different search.</section>{% endfor %}</div></div>'''
    return page(render_template_string(body,listings=listings,q=q,me=getdb().execute('SELECT * FROM users WHERE id=?',(session.get('uid'),)).fetchone() if session.get('uid') else None),'AMT Jobs — Work Shop')

@app.route('/jobs/create',methods=['POST'])
@admin_only
def create_job():
    f=request.form;title=f.get('title','').strip();company=f.get('company','').strip();description=f.get('description','').strip()
    if not title or not company or not description: flash('Job title, company, and description are required.','error')
    else:
        getdb().execute('INSERT INTO jobs(title,company,location,job_type,description,qualifications,application_email,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,\'published\',?,?)',(title[:120],company[:120],f.get('location','').strip()[:120],f.get('job_type','Full-time'),description[:4000],f.get('qualifications','').strip()[:3000],f.get('application_email','').strip()[:200],session['uid'],datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit();flash('Job listing published.')
    return redirect('/jobs')

@app.route('/jobs/<int:jid>/apply',methods=['POST'])
@signed
def apply_job(jid):
    if not getdb().execute("SELECT id FROM jobs WHERE id=? AND status='published'",(jid,)).fetchone(): abort(404)
    try:getdb().execute('INSERT INTO job_applications(job_id,user_id,message,created_at) VALUES(?,?,?,?)',(jid,session['uid'],request.form.get('message','').strip()[:1000],datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit();flash('Your interest has been recorded in this local demo.')
    except DB_INTEGRITY_ERROR:flash('You have already submitted interest for this role.','error')
    return redirect('/jobs')

@app.route('/careers')
def careers():
    body='''<section class="banner"><div class="eyebrow">CAREER AWARENESS FOR AMT</div><h1>Find your <em>aviation path.</em></h1><p>Explore commercial airline and general aviation opportunities, from aircraft maintenance to ground support.</p></section><div class="directory"><section class="card career-intro"><h2>Explore aviation careers</h2><p>Commercial airlines transport passengers and cargo between destinations for payment. They operate aircraft such as Airbus and Boeing planes and need maintenance personnel and ground support crews to keep operations safe and efficient.</p><p><b>Examples:</b> Philippine Airlines, Cebu Pacific, and AirAsia Philippines.</p><p>General Aviation (Gen Av) covers civil aviation outside scheduled commercial airline transport, including private aircraft, flight training, recreational flying, and specialized operations. Mechanics and ground support crews help maintain aircraft and support safe flight operations.</p><p><b>Examples:</b> Private Cessna aircraft, flight-school training planes, and privately operated aircraft.</p></section><style>.career-choice-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin:18px 0}.career-choice{display:flex;align-items:center;gap:14px;text-align:left;background:#fff;border:1px solid var(--line);border-radius:12px;padding:18px;cursor:pointer;color:var(--ink);transition:border-color .18s,box-shadow .18s,transform .18s;width:100%}.career-choice:hover{border-color:var(--blue);transform:translateY(-2px)}.career-choice.active{border:2px solid var(--blue);box-shadow:0 7px 22px #177bd01c;background:#f7fbff}.career-choice-icon{display:grid;place-items:center;flex:0 0 52px;height:52px;border-radius:12px;background:#eaf5fb;font-size:27px}.career-choice strong{display:block;font:800 16px Manrope,sans-serif;margin-bottom:5px}.career-choice small{display:block;color:var(--muted);font-size:11px;line-height:1.6}.career-choice .choice-arrow{margin-left:auto;color:var(--blue);font-size:20px}.career-path-content[hidden]{display:none!important}@media(max-width:650px){.career-choice-grid{grid-template-columns:1fr}}</style><div class="career-choice-grid" role="group" aria-label="Choose a career path"><button class="career-choice active" id="choice-commercial" type="button" onclick="showCareerPath('commercial')" aria-pressed="true"><span class="career-choice-icon" aria-hidden="true">✈️</span><span><strong>Commercial Aviation</strong><small>Airline aircraft mechanic and ground support career paths</small></span><span class="choice-arrow" aria-hidden="true">→</span></button><button class="career-choice" id="choice-general" type="button" onclick="showCareerPath('general')" aria-pressed="false"><span class="career-choice-icon" aria-hidden="true">🛩️</span><span><strong>General Aviation</strong><small>Private aircraft, flight schools, and general aviation maintenance</small></span><span class="choice-arrow" aria-hidden="true">→</span></button></div><div id="career-commercial-content" class="career-path-content"><section class="card path-panel" id="commercial"><span class="tag">COMMERCIAL AIRLINES</span><h2 style="margin-top:10px">Aircraft Mechanic Path</h2><p>A possible route into airline maintenance. Requirements vary by training organization, employer, license category, and current CAAP rules.</p><div class="path-step"><span class="step-number">1</span><div><h3>Finish an Aircraft Maintenance Technology (AMT) course</h3><p>Enroll in an ATOC (Aviation Training Organization Certificate) school and complete the required academic subjects and practical training.</p></div></div><div class="path-step"><span class="step-number">2</span><div><h3>Complete the required MTP and practical training</h3><p>Complete the applicable Maintenance Training Program (MTP), hands-on maintenance training, and any required supervised experience. Follow the requirements of the school or organization (such as Lufthansa, SIAEP, PAL, and others) and CAAP.</p></div></div><div class="path-step"><span class="step-number">3</span><div><h3>Obtain training records and certificates</h3><p>Keep school records, training certificates, practical experience records, and other documents required for the applicable qualification.</p></div></div><div class="path-step"><span class="step-number">4</span><div><h3>Apply for the applicable CAAP AMT license</h3><p>Meet current eligibility requirements, submit the necessary documents, and pass required examinations or practical assessments.</p></div></div><div class="path-step"><span class="step-number">5</span><div><h3>Complete airline-specific training</h3><p>After hiring, complete the airline's required induction, safety, maintenance procedures, and aircraft-type training as applicable.</p></div></div><div class="path-step"><span class="step-number">6</span><div><h3>Start working for a commercial airline</h3><p>Apply for positions such as aircraft maintenance technician or mechanic. Perform only tasks you are trained and authorized to do, with required supervision or approval.</p></div></div><div class="path-note"><b>Important:</b> Completing an AMT course does not automatically grant an aircraft mechanic license. Exact requirements depend on applicable CAAP regulations and the license sought. Airline-specific training and authorization may also be required.</div></section><section class="card path-panel" id="ground-support"><span class="tag">COMMERCIAL AIRLINES</span><h2 style="margin-top:10px">Ground Support Path</h2><p>Potential roles include cabin maintenance technician, ramp agent, baggage handler, or ground equipment operator. Training and licensing needs depend on the specific role.</p><div class="path-step"><span class="step-number">1</span><div><h3>Complete the required education</h3><p>Finish senior high school or the educational qualification required by the employer. An aviation-related course may be helpful depending on the position.</p></div></div><div class="path-step"><span class="step-number">2</span><div><h3>Choose your ground support job</h3><p>Apply for a position such as ramp agent, baggage handler, ground equipment operator, or cabin maintenance technician.</p></div></div><div class="path-step"><span class="step-number">3</span><div><h3>Complete company-required safety training</h3><p>Learn airport safety rules, ramp safety, personal protective equipment, emergency procedures, and safe aircraft handling.</p></div></div><div class="path-step"><span class="step-number">4</span><div><h3>Complete job-specific training</h3><p>Learn baggage handling, ground equipment operation, or cabin inspection and minor maintenance tasks, depending on your assigned role.</p></div></div><div class="path-step"><span class="step-number">5</span><div><h3>Obtain required permits or certifications</h3><p>Complete any required airport access clearance, equipment operator qualification, or technical certification. Not every ground support position requires a CAAP personnel license.</p></div></div><div class="path-step"><span class="step-number">6</span><div><h3>Begin working at the airport</h3><p>Apply to an airline or airport ground handling company and perform assigned duties under required supervision and procedures.</p></div></div><div class="path-note"><b>Important:</b> A cabin maintenance technician is different from a regular ramp or baggage-handling crew member. If a position involves aircraft maintenance, additional technical qualifications, CAAP licensing where applicable, and employer authorization may be required.</div></section></div><div id="career-general-content" class="career-path-content" hidden><section class="card path-panel" id="general-aviation"><span class="tag">GENERAL AVIATION</span><h2 style="margin-top:10px">General Aviation Career Path</h2><p>General aviation employers can include flight schools, private aircraft maintenance facilities, and approved maintenance organizations.</p><div class="path-step"><span class="step-number">1</span><div><h3>Complete an Aircraft Maintenance Technology (AMT) course</h3><p>Study aircraft structures, engines, electrical systems, maintenance practices, and aviation safety.</p></div></div><div class="path-step"><span class="step-number">2</span><div><h3>Complete practical maintenance training</h3><p>Gain supervised experience working with aircraft components, tools, inspection procedures, and maintenance documentation through an appropriate training program.</p></div></div><div class="path-step"><span class="step-number">3</span><div><h3>Complete training and experience records</h3><p>Prepare your diploma, training certificates, practical experience records, and other documents needed for your intended position or license.</p></div></div><div class="path-step"><span class="step-number">4</span><div><h3>Apply for the appropriate CAAP license</h3><p>Meet the current eligibility, knowledge, experience, and practical examination requirements for the applicable Aircraft Maintenance Technician (AMT) license and rating.</p></div></div><div class="path-step"><span class="step-number">5</span><div><h3>Receive aircraft-specific training</h3><p>Learn maintenance procedures for aircraft models operated by a flight school, private owner, or maintenance organization. This may include Cessna piston-engine aircraft.</p></div></div><div class="path-step"><span class="step-number">6</span><div><h3>Apply to a general aviation employer</h3><p>Seek work at a flight school, private aircraft maintenance facility, or approved maintenance organization. Perform tasks within your training, license privileges, and employer authorization.</p></div></div></section></div><script>function showCareerPath(path){const commercial=path==='commercial';document.getElementById('career-commercial-content').hidden=!commercial;document.getElementById('career-general-content').hidden=commercial;const commercialButton=document.getElementById('choice-commercial');const generalButton=document.getElementById('choice-general');commercialButton.classList.toggle('active',commercial);generalButton.classList.toggle('active',!commercial);commercialButton.setAttribute('aria-pressed',String(commercial));generalButton.setAttribute('aria-pressed',String(!commercial));}</script><section class="card pad"><h2>Ready to take the next step?</h2><p class="muted">Explore current roles or ask the community about training and career choices.</p><a class="btn" href="/jobs">Browse AMT jobs ↗</a> <a class="btn" href="/forum">Ask the community ↗</a></section></div>'''
    return page(render_template_string(body),'AMT Career Paths — Work Shop')

@app.route('/licensing')
def licensing():
    body='''<section class="banner"><div class="eyebrow">CAAP LICENSING ROADMAP</div><h1>From training to <em>license application.</em></h1><p>A step-by-step orientation for AMT candidates preparing for licensing requirements in the Philippines.</p></section><div class="directory"><section class="card pad"><span class="tag">BEFORE YOU APPLY</span><h2 style="font:800 21px Manrope;margin:12px 0 4px">Prerequisites</h2><p class="muted">Use this as a preparation checklist, then confirm the latest requirements with CAAP for your specific license category.</p><div class="prereq-grid"><div class="prereq"><strong>Age</strong><span>At least 18 years old.</span></div><div class="prereq"><strong>Language</strong><span>English proficiency.</span></div><div class="prereq"><strong>Qualifications</strong><span>Completion of a CAAP-approved AMT course/training program or meeting the required practical/work experience.</span></div><div class="prereq"><strong>Testing window</strong><span>All required written and practical tests must be completed within 24 months, as applicable to the current rules.</span></div></div></section><section class="card path-panel" style="margin-top:18px"><div class="eyebrow" style="color:#177bd0">APPLICATION ROADMAP</div><h2 style="margin-top:10px">Step-by-step application process</h2><div class="license-step"><div class="license-icon">01</div><div><h3>Prepare documents and test permit application</h3><ul><li>Download and complete the applicable official non-pilot application form, such as Form LCD-001 or Form LCD-003B, from the CAAP FSIS Licensing and Certification Department. Confirm the correct current form before applying.</li><li>Prepare a 2×2 ID photo, valid e-signature, training certificates, and any required instructor endorsements.</li><li>Submit the completed application package to <a href="mailto:airmen_licensing@caap.gov.ph" style="color:#177bd0">airmen_licensing@caap.gov.ph</a> or the designated processing desk, such as <a href="mailto:pcstd@caap.gov.ph" style="color:#177bd0">pcstd@caap.gov.ph</a>, after verifying the current submission instructions.</li><li>Wait for the verified Aeronautical Knowledge Test Permit to arrive by email.</li></ul></div></div><div class="license-step"><div class="license-icon">02</div><div><h3>Take the CAAP written examinations</h3><ul><li>Register and schedule written tests through the CAAP evaluation/testing division.</li><li>Prepare for applicable subject areas, including General, Airframe Structures, Aircraft Systems/Components, Powerplant Theory/Maintenance, and Powerplant Systems/Components.</li></ul></div></div><div class="license-step"><div class="license-icon">03</div><div><h3>Complete the practical and oral skill tests</h3><ul><li>After passing the written exams, register for the applicable practical and oral evaluation.</li><li>At a CAAP-accredited testing facility (for example, PATTS College of Aeronautics, if currently authorized), submit online application forms and required PDF documents through the facility's official portal or form.</li><li>Wait for confirmation and payment instructions, submit proof of payment, and receive the official exam schedule.</li><li>Oral tests may require at least 70% accuracy per subject area; practical projects require proper tool usage and adherence to CAAP-approved maintenance data. Confirm the current assessment standards before testing.</li></ul></div></div><div class="license-step"><div class="license-icon">04</div><div><h3>Submit the final license application</h3><ul><li>Compile passing test results, training and experience records, identification, and completed final application forms.</li><li>Submit the package to the CAAP Central Office Licensing and Certification Department. The stated office schedule is Monday–Friday, 8:00 AM–5:00 PM; confirm current office hours before visiting.</li><li>Pay the applicable airmen license issuance fee and retain copies of your submission and payment records.</li></ul></div></div><div class="path-note"><b>Important:</b> This is an educational guide, not official CAAP advice or a guarantee of eligibility. Forms, email addresses, fees, exam coverage, pass standards, facilities, and deadlines may change. Verify all current requirements directly with the <a href="https://caap.gov.ph/" target="_blank" rel="noopener noreferrer" style="text-decoration:underline">Civil Aviation Authority of the Philippines (CAAP)</a> before submitting documents or making payments.</div></section><section class="card pad"><span class="tag">STUDY MATERIAL</span><h2 style="font:800 21px Manrope;margin:12px 0 8px">CAAP Reviewer</h2><p class="muted">Open the uploaded CAAP reviewer PDF for subject-based online practice quizzes, including Aircraft Engineering, Aircraft Maintenance, Airframe Rating, Airlaw, Human Performance, NatSci, and Powerplant Rating.</p><p><a class="btn" href="/static/CAAP_20REVIEWER.pdf" target="_blank" rel="noopener">Open CAAP Reviewer PDF ↗</a> <a href="/static/CAAP_20REVIEWER.pdf" download style="color:#177bd0;font-weight:700;font-size:11px">Download PDF</a></p><iframe title="CAAP Reviewer PDF" src="/static/CAAP_20REVIEWER.pdf" style="width:100%;height:620px;border:1px solid #e3eaf0;border-radius:8px"></iframe><p class="muted">This reviewer is study material, not an official CAAP publication or confirmation of current licensing requirements. Verify requirements with CAAP.</p></section><section class="card pad"><h2>Need help preparing?</h2><p class="muted">Ask a licensing or training question in the Work Shop community. Do not post personal identity documents or license images in public forum posts.</p><a class="btn" href="/forum">Ask the community ↗</a></section></div>'''
    return page(render_template_string(body),'CAAP AMT Licensing Roadmap — Work Shop')

@app.route('/forum',methods=['GET','POST'])
def forum():
    mark_section_seen('forum')
    if request.method=='POST':
        if not session.get('uid'): return redirect(url_for('login',next='/forum'))
        title=request.form.get('title','').strip();body=request.form.get('body','').strip();category=request.form.get('category','General AMT')
        allowed=['General AMT','Licensing','Training & Exams','Technical Question','Career Advice']
        if not title or not body: flash('Add a question title and details.','error')
        elif len(title)>180 or len(body)>4000: flash('Please keep the title under 180 characters and details under 4,000 characters.','error')
        else:getdb().execute('INSERT INTO forum_questions(user_id,title,body,category,status,created_at) VALUES(?,?,?,?,\'published\',?)',(session['uid'],title,body,category if category in allowed else allowed[0],datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit();flash('Your question has been posted.')
        return redirect('/forum')
    questions=getdb().execute("SELECT q.*,u.name,u.account_type,u.license_status,u.title AS user_title,(SELECT COUNT(*) FROM forum_replies r WHERE r.question_id=q.id) reply_count FROM forum_questions q JOIN users u ON u.id=q.user_id WHERE q.status='published' ORDER BY q.id DESC").fetchall()
    replies={q['id']:getdb().execute('SELECT r.*,u.name,u.account_type,u.license_status FROM forum_replies r JOIN users u ON u.id=r.user_id WHERE r.question_id=? ORDER BY r.id',(q['id'],)).fetchall() for q in questions}
    body='''<section class="banner"><div class="eyebrow">QUERY RESOLUTION · AMT FORUM</div><h1>Ask, learn, and <em>solve together.</em></h1><p>Share questions about training, maintenance careers, licensing pathways, and workplace learning.</p></section><div class="directory">{% if me %}<section class="card formcard"><h2>Ask the community</h2><form method="post"><label>Question title<input name="title" required maxlength="180" placeholder="What would you like help understanding?"></label><label>Topic<select name="category"><option>General AMT</option><option>Licensing</option><option>Training & Exams</option><option>Technical Question</option><option>Career Advice</option></select></label><label>Details<textarea name="body" required rows="4" maxlength="4000" placeholder="Add context. Do not include confidential aircraft, employer, or personal information."></textarea></label><button class="btn">Post question ↗</button></form></section>{% else %}<section class="card pad"><b>Have a question?</b><p class="muted">Sign in to post questions and replies.</p><a class="btn" href="/login?next=/forum">Sign in</a></section>{% endif %}<div class="itemlist">{% for q in questions %}<article class="card itemcard forum-question"><div class="forum-question-top"><span class="tag">{{ q.category }}</span><span class="itemmeta">{{ q.reply_count }} {{ 'reply' if q.reply_count == 1 else 'replies' }}</span></div><h3>{{ q.title }}</h3><div class="itemmeta">Asked by <a href="/people/{{ q.user_id }}" class="profile-link">{{ q.name }}</a> {% if q.account_type == 'student' %}🎓 Student{% elif q.account_type == 'fresh_graduate' %}🎓 Fresh Graduate{% elif q.account_type == 'professional' and q.license_status == 'approved' %}🔧 Licensed Professional{% elif q.account_type == 'professional' and q.license_status == 'pending' %}⏳ License Pending{% endif %} · {{ q.created_at }} · {{ q.reply_count }} replies</div><p class="forum-question-body">{{ q.body }}</p><div class="forum-replies"><div class="forum-replies-head"><span>COMMUNITY ANSWERS</span><span>{{ replies[q.id]|length }} posted</span></div>{% for r in replies[q.id] %}<div class="answer"><div class="answer-avatar">{{ r.name[:1]|upper }}</div><div class="answer-content"><div class="answer-head"><strong><a href="/people/{{ r.user_id }}" class="profile-link">{{ r.name }}</a> {% if r.account_type == 'student' %}<span class="identity-badge">🎓 Student</span>{% elif r.account_type == 'fresh_graduate' %}<span class="identity-badge">🎓 Fresh Graduate</span>{% elif r.account_type == 'professional' and r.license_status == 'approved' %}<span class="identity-badge">🔧 Licensed Professional</span>{% elif r.account_type == 'professional' and r.license_status == 'pending' %}<span class="identity-badge">⏳ License Pending</span>{% endif %}</strong><small>{{ r.created_at }}</small></div><p>{{ r.body }}</p></div></div>{% else %}<p class="muted">No replies yet. Share a helpful answer or resource to get the conversation started.</p>{% endfor %}</div>{% if me %}<form class="reply-composer" method="post" action="/forum/{{ q.id }}/reply"><div class="reply-composer-head"><div class="answer-avatar">{{ me.name[:1]|upper }}</div><div><strong>Write a reply</strong><small>Be respectful, specific, and safety-minded.</small></div></div><textarea name="body" rows="3" required maxlength="2000" placeholder="Share your experience, steps you tried, or a useful resource…"></textarea><div class="reply-composer-foot"><small>Up to 2,000 characters · Avoid confidential or identifying details.</small><button class="btn reply-btn" type="submit">Post reply ↗</button></div></form>{% else %}<p class="muted"><a href="/login?next=/forum">Sign in</a> to share a reply.</p>{% endif %}</article>{% else %}<section class="card pad">No questions yet. Be the first to start a discussion.</section>{% endfor %}</div></div>'''
    return page(render_template_string(body,questions=questions,replies=replies,me=getdb().execute('SELECT * FROM users WHERE id=?',(session.get('uid'),)).fetchone() if session.get('uid') else None),'AMT Forum — Work Shop')

@app.route('/forum/<int:qid>/reply',methods=['POST'])
@signed
def forum_reply(qid):
    body=request.form.get('body','').strip()
    if body and getdb().execute("SELECT id FROM forum_questions WHERE id=? AND status='published'",(qid,)).fetchone():getdb().execute('INSERT INTO forum_replies(question_id,user_id,body,created_at) VALUES(?,?,?,?)',(qid,session['uid'],body[:2000],datetime.now().strftime('%Y-%m-%d %H:%M:%S')));getdb().commit();flash('Reply posted.')
    return redirect('/forum')


@app.route('/messages')
@signed
def messages():
    mark_section_seen('messages')
    uid=session['uid']; c=getdb()
    # The inbox previews the latest message in each conversation, so opening it
    # counts as viewing incoming messages and clears their unread indicators.
    read_time=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    c.execute('UPDATE messages SET read_at=? WHERE recipient_id=? AND read_at IS NULL',(read_time,uid))
    c.execute("UPDATE notifications SET read_at=? WHERE recipient_id=? AND kind='message' AND read_at IS NULL",(read_time,uid))
    c.commit()
    conversations=c.execute('''SELECT u.id,u.name,u.title,u.account_type,u.license_status,
        (SELECT body FROM messages m WHERE (m.sender_id=? AND m.recipient_id=u.id) OR (m.sender_id=u.id AND m.recipient_id=?) ORDER BY m.id DESC LIMIT 1) AS last_body,
        (SELECT created_at FROM messages m WHERE (m.sender_id=? AND m.recipient_id=u.id) OR (m.sender_id=u.id AND m.recipient_id=?) ORDER BY m.id DESC LIMIT 1) AS last_time,
        (SELECT COUNT(*) FROM messages m WHERE m.sender_id=u.id AND m.recipient_id=? AND m.read_at IS NULL) AS unread
        FROM users u WHERE u.id != ? AND u.role='member' AND EXISTS(SELECT 1 FROM messages m WHERE (m.sender_id=? AND m.recipient_id=u.id) OR (m.sender_id=u.id AND m.recipient_id=?))
        ORDER BY last_time DESC''', (uid,uid,uid,uid,uid,uid,uid,uid)).fetchall()
    people=c.execute("SELECT id,name,title,account_type,license_status FROM users WHERE role='member' AND id!=? ORDER BY name",(uid,)).fetchall()
    body='''<section class="banner"><div class="eyebrow">PRIVATE COMMUNITY MESSAGES</div><h1>Keep the <em>conversation going.</em></h1><p>Send direct messages to other Work Shop members about careers, training, and aviation topics.</p></section><div class="directory"><section class="card pad"><div class="sectionhead"><div><div class="smallcap">YOUR INBOX</div><h2>Conversations</h2></div></div>{% for c in conversations %}<a href="/messages/{{ c.id }}" style="display:flex;gap:12px;align-items:center;padding:14px 0;border-bottom:1px solid #edf1f4"><div class="avatar">{{ c.name[0] }}</div><div style="flex:1;min-width:0"><strong>{{ c.name }}</strong><div class="muted">{{ c.title }}</div><div class="muted" style="margin-top:5px">{{ c.last_body[:100] }}{% if c.last_body|length>100 %}…{% endif %}</div></div><div style="text-align:right"><small class="muted">{{ c.last_time }}</small>{% if c.unread %}<div><span class="tag">{{ c.unread }} new</span></div>{% endif %}</div></a>{% else %}<p class="muted">No conversations yet. Start a message by choosing a member below.</p>{% endfor %}</section><section class="card pad" style="margin-top:16px"><div class="smallcap">START A CONVERSATION</div><h2 style="font:800 20px Manrope;margin:8px 0 14px">Members</h2><div class="members">{% for p in people %}<article style="display:flex;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid #edf1f4"><div class="avatar">{{ p.name[0] }}</div><div style="flex:1"><strong>{{ p.name }}</strong><div class="muted">{{ p.title }}</div></div><a class="btn" href="/messages/{{ p.id }}">Message ↗</a></article>{% endfor %}</div></section></div>'''
    return page(render_template_string(body,conversations=conversations,people=people),'Messages — Work Shop')

@app.route('/messages/<int:uid>',methods=['GET','POST'])
@signed
def message_thread(uid):
    me_id=session['uid']
    recipient=getdb().execute("SELECT id,name,title,account_type,license_status FROM users WHERE id=? AND role='member'",(uid,)).fetchone()
    if not recipient or uid==me_id: abort(404)
    c=getdb()
    if request.method=='POST':
        body=request.form.get('body','').strip()
        if not body:
            flash('Write a message before sending.','error')
        elif len(body)>4000:
            flash('Messages must be 4,000 characters or fewer.','error')
        else:
            c.execute('INSERT INTO messages(sender_id,recipient_id,body,created_at) VALUES(?,?,?,?)',(me_id,uid,body,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            actor=c.execute('SELECT name FROM users WHERE id=?',(me_id,)).fetchone()
            c.execute('INSERT INTO notifications(recipient_id,actor_id,kind,message,target_url,created_at) VALUES(?,?,?,?,?,?)',(uid,me_id,'message',f"{actor['name']} sent you a message.",f'/messages/{me_id}',datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            c.commit()
        return redirect('/messages/'+str(uid))
    read_time=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    c.execute('UPDATE messages SET read_at=? WHERE sender_id=? AND recipient_id=? AND read_at IS NULL',(read_time,uid,me_id))
    c.execute("UPDATE notifications SET read_at=? WHERE recipient_id=? AND actor_id=? AND kind='message' AND read_at IS NULL",(read_time,me_id,uid))
    c.commit()
    thread=c.execute('''SELECT m.*,s.name AS sender_name FROM messages m JOIN users s ON s.id=m.sender_id WHERE (m.sender_id=? AND m.recipient_id=?) OR (m.sender_id=? AND m.recipient_id=?) ORDER BY m.id ASC''',(me_id,uid,uid,me_id)).fetchall()
    body='''<div class="directory"><a class="people-link" href="/messages">← Back to inbox</a><section class="card pad" style="margin-top:12px"><div class="row"><div class="avatar">{{ recipient.name[0] }}</div><div><h2 style="font:800 21px Manrope;margin:0">{{ recipient.name }}</h2><div class="muted">{{ recipient.title }}</div></div></div><div style="margin:20px 0;display:grid;gap:12px;min-height:160px;max-height:55vh;overflow-y:auto">{% for m in thread %}<div style="display:flex;justify-content:{{ 'flex-end' if m.sender_id==me_id else 'flex-start' }}"><div style="max-width:80%;background:{{ '#e5f3ff' if m.sender_id==me_id else '#f2f5f7' }};padding:12px 14px;border-radius:12px"><div style="font-weight:800;font-size:10px;margin-bottom:5px">{{ 'You' if m.sender_id==me_id else m.sender_name }}</div><div style="white-space:pre-wrap;line-height:1.65">{{ m.body }}</div><small class="muted">{{ m.created_at }}</small></div></div>{% else %}<p class="muted">This is the beginning of your conversation. Send the first message below.</p>{% endfor %}</div><form method="post" style="border-top:1px solid #e3eaf0;padding-top:14px"><label for="message-body">Message</label><textarea id="message-body" name="body" rows="4" required maxlength="4000" placeholder="Write a message…" style="width:100%;border:1px solid #e3eaf0;border-radius:8px;padding:12px"></textarea><div style="display:flex;justify-content:space-between;align-items:center;margin-top:9px"><small class="muted">Up to 4,000 characters. Do not send passwords or sensitive documents.</small><button class="btn" type="submit">Send message ↗</button></div></form></section></div>'''
    return page(render_template_string(body,recipient=recipient,thread=thread,me_id=me_id),'Conversation — Work Shop')

@app.route('/admin')
@admin_only

def admin():
    c=getdb();stats={'members':c.execute("SELECT count(*) AS total FROM users WHERE role='member'").fetchone()['total'],'posts':c.execute('SELECT count(*) AS total FROM posts').fetchone()['total'],'published':c.execute("SELECT count(*) AS total FROM posts WHERE status='published'").fetchone()['total'],'comments':c.execute('SELECT count(*) AS total FROM comments').fetchone()['total'],'jobs':c.execute("SELECT count(*) AS total FROM jobs WHERE status='published'").fetchone()['total'],'questions':c.execute("SELECT count(*) AS total FROM forum_questions WHERE status='published'").fetchone()['total']};posts=c.execute('SELECT p.*,u.name FROM posts p JOIN users u ON u.id=p.user_id ORDER BY p.id DESC').fetchall();users=c.execute('SELECT * FROM users ORDER BY id DESC').fetchall();license_users=c.execute("SELECT * FROM users WHERE account_type='professional' AND license_image!='' AND license_status='pending' ORDER BY id DESC").fetchall();jobs_list=c.execute('SELECT * FROM jobs ORDER BY id DESC').fetchall();questions=c.execute('SELECT q.*,u.name FROM forum_questions q JOIN users u ON u.id=q.user_id ORDER BY q.id DESC').fetchall()
    b='''<div class="adminlayout"><aside class="side"><h3>✈ WORK SHOP<br><small>CONTENT STUDIO</small></h3><a href="#overview">▦ Overview</a><a href="#posts">▤ Content management</a><a href="#members">♙ Members</a><a href="#licenses">✓ License verification</a><a href="#jobs">✈ AMT jobs</a><a href="#forum">▤ Forum</a><a href="/">↗ View public site</a><a href="/logout">Sign out</a></aside><section class="adminmain"><div class="eyebrow" style="color:#718699">ADMINISTRATION / CONTENT STUDIO</div><h1 style="font:800 29px Manrope;margin:9px 0">Command center</h1><p class="muted">Manage the Work Shop aviation community and content.</p><div class="stats" id="overview">{% for label,val in [('MEMBERS',stats.members),('TOTAL POSTS',stats.posts),('PUBLISHED',stats.published),('COMMENTS',stats.comments),('LIVE JOBS',stats.jobs),('FORUM QUESTIONS',stats.questions)] %}<div class="stat"><small>{{ label }}</small><strong>{{ val }}</strong></div>{% endfor %}</div><h2 id="posts" style="font:700 20px Manrope">Content management</h2><div class="tablebox"><table><thead><tr><th>POST / AUTHOR</th><th>CATEGORY</th><th>STATUS</th><th>CREATED</th><th>ACTIONS</th></tr></thead><tbody>{% for p in posts %}<tr><td><strong>{{ p.content[:85] }}{% if p.content|length>85 %}…{% endif %}</strong><small>By {{ p.name }} · #{{ p.id }}</small></td><td>{{ p.category }}</td><td><span class="status status-{{ p.status }}">{{ p.status }}</span></td><td>{{ p.created_at }}</td><td><form style="display:inline" method="post" action="/admin/post/{{ p.id }}/status"><input type="hidden" name="status" value="{{ 'draft' if p.status=='published' else 'published' }}"><button class="tablebtn">{{ 'Unpublish' if p.status=='published' else 'Publish' }}</button></form> <form style="display:inline" method="post" action="/admin/post/{{ p.id }}/delete" onsubmit="return confirm('Delete this post permanently?')"><button class="tablebtn danger">Delete</button></form></td></tr>{% endfor %}</tbody></table></div><h2 id="members" style="font:700 20px Manrope">Member directory</h2><div class="tablebox"><table><thead><tr><th>MEMBER</th><th>TITLE</th><th>COMPANY</th><th>ROLE</th><th>ACCESS</th><th>ACCOUNT</th></tr></thead><tbody>{% for u in users %}<tr><td><strong>{{ u.name }}</strong><small>{{ u.email }}</small></td><td>{{ u.title }}</td><td>{{ u.company }}</td><td><span class="status status-{{ u.role }}">{{ u.role }}</span></td><td><form method="post" action="/admin/member/{{ u.id }}/role"><select name="role"><option value="member" {% if u.role=='member' %}selected{% endif %}>Member</option><option value="admin" {% if u.role=='admin' %}selected{% endif %}>Admin</option></select> <button class="tablebtn">Save</button></form></td><td>{% if u.id != me.id %}<form method="post" action="/admin/member/{{ u.id }}/delete" onsubmit="return confirm('Permanently delete this account and its posts, comments, messages, and related data? This cannot be undone.')"><button class="tablebtn danger">Delete account</button></form>{% else %}<small class="muted">Current account</small>{% endif %}</td></tr>{% endfor %}</tbody></table></div><p class="muted">Grant admin access only to trusted administrators. Account deletion permanently removes the member's associated community data.</p><h2 id="licenses" style="font:700 20px Manrope">License verification</h2><p class="muted">Review uploaded license images. Approving a submission only records this site's review and is not an official licensing determination.</p><div class="tablebox"><table><thead><tr><th>MEMBER</th><th>LICENSE NUMBER</th><th>IMAGE</th><th>STATUS</th><th>REVIEW</th></tr></thead><tbody>{% for u in license_users %}<tr><td><strong>{{ u.name }}</strong><small>{{ u.email }}</small></td><td>{{ u.license_number }}</td><td><a href="/admin/license-image/{{ u.id }}" target="_blank" rel="noopener">View image ↗</a></td><td><span class="status status-{{ u.license_status }}">{{ u.license_status }}</span></td><td><form method="post" action="/admin/license/{{ u.id }}/review"><button class="tablebtn" name="status" value="approved">Approve</button> <button class="tablebtn danger" name="status" value="rejected">Reject</button></form></td></tr>{% else %}<tr><td colspan="5">No license submissions yet.</td></tr>{% endfor %}</tbody></table></div><h2 id="jobs" style="font:700 20px Manrope">AMT job listings</h2><p class="muted">Create listings from the Jobs page. Use the listing action to publish or unpublish roles.</p><div class="tablebox"><table><thead><tr><th>ROLE / COMPANY</th><th>LOCATION</th><th>STATUS</th><th>CREATED</th><th>ACTION</th></tr></thead><tbody>{% for j in jobs_list %}<tr><td><strong>{{ j.title }}</strong><small>{{ j.company }}</small></td><td>{{ j.location }}</td><td><span class="status status-{{ j.status }}">{{ j.status }}</span></td><td>{{ j.created_at }}</td><td><form method="post" action="/admin/job/{{ j.id }}/status"><input type="hidden" name="status" value="{{ 'draft' if j.status=='published' else 'published' }}"><button class="tablebtn">{{ 'Unpublish' if j.status=='published' else 'Publish' }}</button></form></td></tr>{% endfor %}</tbody></table></div><h2 id="forum" style="font:700 20px Manrope">AMT forum moderation</h2><div class="tablebox"><table><thead><tr><th>QUESTION</th><th>AUTHOR</th><th>TOPIC</th><th>STATUS</th><th>ACTION</th></tr></thead><tbody>{% for q in questions %}<tr><td><strong>{{ q.title }}</strong><small>{{ q.body[:90] }}</small></td><td>{{ q.name }}</td><td>{{ q.category }}</td><td><span class="status status-{{ q.status }}">{{ q.status }}</span></td><td><form method="post" action="/admin/question/{{ q.id }}/status"><input type="hidden" name="status" value="{{ 'draft' if q.status=='published' else 'published' }}"><button class="tablebtn">{{ 'Hide' if q.status=='published' else 'Publish' }}</button></form></td></tr>{% endfor %}</tbody></table></div></section></div>'''
    return page(render_template_string(b,stats=stats,posts=posts,users=users,license_users=license_users,jobs_list=jobs_list,questions=questions),'Admin CMS — Work Shop')
@app.route('/admin/license-image/<int:uid>')
@admin_only
def admin_license_image(uid):
    user=getdb().execute('SELECT license_image FROM users WHERE id=?',(uid,)).fetchone()
    if not user or not user['license_image']:
        abort(404)
    return send_from_directory(UPLOAD_DIR,user['license_image'],as_attachment=False)

@app.route('/admin/license/<int:uid>/review',methods=['POST'])
@admin_only
def review_license(uid):
    status=request.form.get('status')
    if status not in ('approved','rejected'):
        abort(400)
    cur=getdb().execute("UPDATE users SET license_status=?, license_review_note='' WHERE id=? AND account_type='professional' AND license_image!=''",(status,uid))
    getdb().commit()
    flash('License submission marked '+status+'.' if cur.rowcount else 'License submission not found.','success' if cur.rowcount else 'error')
    return redirect('/admin#licenses')

@app.route('/admin/job/<int:jid>/status',methods=['POST'])
@admin_only
def job_status(jid):
    status=request.form.get('status')
    if status not in ('published','draft'):abort(400)
    getdb().execute('UPDATE jobs SET status=? WHERE id=?',(status,jid));getdb().commit();flash('Job listing status updated.');return redirect('/admin#jobs')

@app.route('/admin/question/<int:qid>/status',methods=['POST'])
@admin_only
def question_status(qid):
    status=request.form.get('status')
    if status not in ('published','draft'):abort(400)
    getdb().execute('UPDATE forum_questions SET status=? WHERE id=?',(status,qid));getdb().commit();flash('Forum question status updated.');return redirect('/admin#forum')

@app.route('/admin/post/<int:pid>/status',methods=['POST'])
@admin_only
def post_status(pid):
    s=request.form.get('status')
    if s not in ('published','draft'):abort(400)
    getdb().execute('UPDATE posts SET status=? WHERE id=?',(s,pid));getdb().commit();flash('Post status updated.');return redirect('/admin#posts')
@app.route('/admin/post/<int:pid>/delete',methods=['POST'])
@admin_only
def post_delete(pid):getdb().execute('DELETE FROM posts WHERE id=?',(pid,));getdb().commit();flash('Post deleted.');return redirect('/admin#posts')
@app.route('/admin/member/<int:uid>/role',methods=['POST'])
@admin_only
def role_update(uid):
    r=request.form.get('role')
    if r not in ('admin','member'):abort(400)
    if uid==session['uid'] and r!='admin':flash('You cannot remove your own admin access.','error')
    else:getdb().execute('UPDATE users SET role=? WHERE id=?',(r,uid));getdb().commit();flash('Member role updated.')
    return redirect('/admin#members')
@app.errorhandler(403)
def forbidden(e):return page('<div class="wrap card pad"><h1>Admin access required</h1><p class="muted">Sign in with an administrator account to open the CMS.</p><a class="btn" href="/">Return to feed</a></div>','Access denied'),403
@app.route('/admin/member/<int:uid>/delete',methods=['POST'])
@admin_only
def member_delete(uid):
    if uid==session['uid']:
        flash('You cannot delete the administrator account you are currently using.','error')
        return redirect('/admin#members')
    c=getdb()
    target=c.execute('SELECT id,name,role,license_image FROM users WHERE id=?',(uid,)).fetchone()
    if not target:
        flash('Account not found.','error')
        return redirect('/admin#members')
    if target['role']=='admin':
        admins=c.execute("SELECT COUNT(*) AS total FROM users WHERE role='admin'").fetchone()['total']
        if admins<=1:
            flash('You cannot delete the only administrator account.','error')
            return redirect('/admin#members')
    # jobs.created_by is intentionally retained as a nullable historical reference.
    c.execute('UPDATE jobs SET created_by=NULL WHERE created_by=?',(uid,))
    c.execute('DELETE FROM password_reset_codes WHERE email=(SELECT email FROM users WHERE id=?)',(uid,))
    c.execute('DELETE FROM users WHERE id=?',(uid,))
    c.commit()
    if target['license_image']:
        try: os.remove(os.path.join(UPLOAD_DIR,target['license_image']))
        except OSError: pass
    flash(f"Account for {target['name']} deleted. Associated community data was removed.")
    return redirect('/admin#members')

@app.route('/like/<int:pid>',methods=['POST'])
@signed
def toggle_like(pid):
    c=getdb(); me_id=session['uid']
    post=c.execute("SELECT id,user_id FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
    if not post: abort(404)
    existing=c.execute('SELECT id FROM post_likes WHERE post_id=? AND user_id=?',(pid,me_id)).fetchone()
    if existing:
        c.execute('DELETE FROM post_likes WHERE id=?',(existing['id'],))
    else:
        c.execute('INSERT INTO post_likes(post_id,user_id,created_at) VALUES(?,?,?)',(pid,me_id,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        if post['user_id']!=me_id:
            actor=c.execute('SELECT name FROM users WHERE id=?',(me_id,)).fetchone()
            c.execute('INSERT INTO notifications(recipient_id,actor_id,kind,message,target_url,created_at) VALUES(?,?,?,?,?,?)',(post['user_id'],me_id,'like',f"{actor['name']} liked your post.",f'/#post-{pid}',datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    c.commit()
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else f'/#post-{pid}')

@app.route('/share/<int:pid>',methods=['POST'])
@signed
def share_post(pid):
    c=getdb(); me_id=session['uid']
    post=c.execute("SELECT id FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
    if not post: abort(404)
    try:
        c.execute('INSERT INTO post_shares(post_id,user_id,created_at) VALUES(?,?,?)',(pid,me_id,datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        c.commit(); flash('Post shared to your profile.')
    except DB_INTEGRITY_ERROR:
        flash('You have already shared this post to your profile.','error')
    return redirect(f'/people/{me_id}#shared-posts')

@app.route('/unshare/<int:pid>',methods=['POST'])
@signed
def unshare_post(pid):
    c=getdb()
    c.execute('DELETE FROM post_shares WHERE post_id=? AND user_id=?',(pid,session['uid']))
    c.commit()
    flash('Shared post removed from your profile.')
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else '/profile#shared-posts')

@app.route('/notifications')
@signed
def notifications():
    uid=session['uid']; c=getdb()
    requests_in=c.execute("SELECT cn.id AS connection_id,COALESCE((SELECT n.created_at FROM notifications n WHERE n.recipient_id=cn.addressee_id AND n.actor_id=cn.requester_id AND n.kind='connection' ORDER BY n.id DESC LIMIT 1),'') AS created_at,u.id AS actor_id,u.name AS actor_name,u.title,u.company FROM connections cn JOIN users u ON u.id=cn.requester_id WHERE cn.addressee_id=? AND cn.status='pending' ORDER BY cn.id DESC",(uid,)).fetchall()
    items=c.execute("SELECT n.*,u.name AS actor_name FROM notifications n LEFT JOIN users u ON u.id=n.actor_id WHERE n.recipient_id=? AND n.kind NOT IN ('connection') ORDER BY n.id DESC LIMIT 100",(uid,)).fetchall()
    c.execute('UPDATE notifications SET read_at=? WHERE recipient_id=? AND read_at IS NULL',(datetime.now().strftime('%Y-%m-%d %H:%M:%S'),uid)); c.commit()
    body='''<section class="banner"><div class="eyebrow">YOUR COMMUNITY ACTIVITY</div><h1>Notifications</h1><p>Manage connection requests and keep up with activity across your network.</p></section><div class="directory"><section class="card pad"><div class="sectionhead"><h2>Connection requests</h2><span class="muted">{{ requests_in|length }} waiting</span></div>{% for r in requests_in %}<div style="display:flex;gap:12px;align-items:center;padding:14px 0;border-bottom:1px solid #edf1f4"><div class="avatar">{{ r.actor_name[0] }}</div><div style="flex:1"><strong><a href="/people/{{ r.actor_id }}">{{ r.actor_name }}</a></strong><div class="muted">{{ r.title }}{% if r.company %} · {{ r.company }}{% endif %}</div><small class="muted">Requested {{ r.created_at }}</small></div><form method="post" action="/connections/{{ r.connection_id }}/accept"><button class="btn">Accept</button></form><form method="post" action="/connections/{{ r.connection_id }}/decline"><button class="tablebtn danger">Decline</button></form></div>{% else %}<p class="muted">No pending connection requests.</p>{% endfor %}</section><section class="card pad" style="margin-top:16px"><div class="sectionhead"><h2>Recent activity</h2><span class="muted">Latest 100 updates</span></div>{% for n in items %}<a href="{{ n.target_url }}" style="display:block;padding:15px 4px;border-bottom:1px solid #edf1f4"><strong>{{ n.message }}</strong><div class="muted" style="margin-top:5px">{{ n.created_at }}{% if n.actor_name %} · {{ n.actor_name }}{% endif %}</div></a>{% else %}<p class="muted">No recent activity.</p>{% endfor %}</section></div>'''
    return page(render_template_string(body,items=items,requests_in=requests_in),'Notifications — Work Shop')


init_db()
if __name__=='__main__':
    app.run(debug=False,port=int(os.environ.get('PORT',5000)))
