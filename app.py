from flask import Flask, request, redirect, url_for, jsonify, flash, get_flashed_messages
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import RequestEntityTooLarge
from flask_socketio import SocketIO, emit, join_room, leave_room
from datetime import datetime, timedelta
import os
import uuid
import re

app = Flask(__name__)
app.secret_key = 'nexuspulse-super-secret-key-change-this'

# --- Upload configuration ---
UPLOAD_FOLDER = 'static/uploads'
AVATAR_FOLDER = 'static/avatars'
VIDEO_FOLDER = 'static/videos'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'mp4', 'webm', 'mov'}
MAX_FILE_SIZE = 50 * 1024 * 1024

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = MAX_FILE_SIZE

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(AVATAR_FOLDER, exist_ok=True)
os.makedirs(VIDEO_FOLDER, exist_ok=True)

import os
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///nexuspulse.db').replace('postgres://', 'postgresql://')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# --- SocketIO ---
socketio = SocketIO(app, cors_allowed_origins="*")

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

# --- Helpers ---
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def is_video_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in {'mp4', 'webm', 'mov'}

def extract_hashtags(text):
    return re.findall(r'#(\w+)', text)

# ============================================================
# MODELS
# ============================================================
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    profile_pic = db.Column(db.String(300), nullable=True, default=None)
    is_premium = db.Column(db.Boolean, default=False)
    premium_since = db.Column(db.DateTime, nullable=True)
    has_used_pulse_unlock = db.Column(db.Boolean, default=False)
    signup_order = db.Column(db.Integer, nullable=True)
    premium_expiry = db.Column(db.DateTime, nullable=True)
    is_owner = db.Column(db.Boolean, default=False)
    
    posts = db.relationship('Post', backref='author', lazy=True, cascade="all, delete-orphan")
    comments = db.relationship('Comment', backref='author', lazy=True, cascade="all, delete-orphan")
    sent_messages = db.relationship('Message', foreign_keys='Message.sender_id', backref='sender', lazy=True, cascade="all, delete-orphan")
    received_messages = db.relationship('Message', foreign_keys='Message.receiver_id', backref='receiver', lazy=True, cascade="all, delete-orphan")
    stories = db.relationship('Story', backref='author', lazy=True, cascade="all, delete-orphan")
    followers = db.relationship('Follow', foreign_keys='Follow.followed_id', backref='followed_user', lazy='dynamic', cascade="all, delete-orphan")
    following = db.relationship('Follow', foreign_keys='Follow.follower_id', backref='follower_user', lazy='dynamic', cascade="all, delete-orphan")

    def get_pulse(self):
        if self.is_owner:
            return 999999999
        return sum(post.score for post in self.posts)

    def get_pulse_level(self):
        pulse = self.get_pulse()
        if pulse >= 50000: return "Nexus Pulse Legend"
        elif pulse >= 25000: return "Myth"
        elif pulse >= 10000: return "Icon"
        elif pulse >= 5000: return "Legend"
        elif pulse >= 2000: return "Pulse Leader"
        elif pulse >= 1000: return "Influencer"
        elif pulse >= 500: return "Community Member"
        elif pulse >= 250: return "Contributor"
        elif pulse >= 100: return "Rookie"
        else: return "Newbie"

    def is_founding_member(self):
        if not self.signup_order or self.signup_order > 100:
            return False
        if self.premium_expiry:
            return self.premium_expiry > datetime.utcnow()
        return self.is_premium

    def get_premium_status(self):
        if self.is_founding_member():
            days_left = (self.premium_expiry - datetime.utcnow()).days
            return f"Founding Member (Trial: {days_left} days left)"
        elif self.is_premium:
            return "Premium Member"
        else:
            return "Free Member"
            
    def followed_by(self, user):
        return Follow.query.filter_by(follower_id=user.id, followed_id=self.id).first() is not None

class Follow(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    follower_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    followed_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('follower_id', 'followed_id', name='_follow_uc'),)

class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    type = db.Column(db.String(50), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=True)
    comment_id = db.Column(db.Integer, db.ForeignKey('comment.id'), nullable=True)
    is_read = db.Column(db.Boolean, default=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    actor = db.relationship('User', foreign_keys=[actor_id])
    post = db.relationship('Post', foreign_keys=[post_id])
    comment = db.relationship('Comment', foreign_keys=[comment_id])

class Block(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    blocker_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    blocked_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('blocker_id', 'blocked_id', name='_block_uc'),)
    blocker = db.relationship('User', foreign_keys=[blocker_id])
    blocked = db.relationship('User', foreign_keys=[blocked_id])

class Report(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=True)
    comment_id = db.Column(db.Integer, db.ForeignKey('comment.id'), nullable=True)
    reason = db.Column(db.String(200), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    resolved = db.Column(db.Boolean, default=False)
    dismissed = db.Column(db.Boolean, default=False)
    __table_args__ = (
        db.UniqueConstraint('user_id', 'post_id', name='_report_post_uc'),
        db.UniqueConstraint('user_id', 'comment_id', name='_report_comment_uc'),
    )
    user = db.relationship('User', foreign_keys=[user_id])
    post = db.relationship('Post', foreign_keys=[post_id])
    comment = db.relationship('Comment', foreign_keys=[comment_id])

class Hashtag(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)
    posts = db.relationship('PostHashtag', backref='hashtag', lazy=True, cascade="all, delete-orphan")
    
    def get_count(self):
        return len(self.posts)
    
    def get_score(self):
        week_ago = datetime.utcnow() - timedelta(days=7)
        recent = 0
        for ph in self.posts:
            if ph.post.timestamp > week_ago:
                recent += 1
        return recent

class Post(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    content = db.Column(db.Text, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    score = db.Column(db.Integer, default=0)
    image_url = db.Column(db.String(300), nullable=True, default=None)
    video_url = db.Column(db.String(300), nullable=True, default=None)
    hidden = db.Column(db.Boolean, default=False)
    votes = db.relationship('Vote', backref='post', lazy=True, cascade="all, delete-orphan")
    comments = db.relationship('Comment', backref='post', lazy=True, cascade="all, delete-orphan")
    hashtags = db.relationship('PostHashtag', backref='post', lazy=True, cascade="all, delete-orphan")
    poll = db.relationship('Poll', backref='post', lazy=True, uselist=False, cascade="all, delete-orphan")
    reports = db.relationship('Report', backref='reported_post', lazy=True, cascade="all, delete-orphan")

class PostHashtag(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    hashtag_id = db.Column(db.Integer, db.ForeignKey('hashtag.id'), nullable=False)

class Vote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    value = db.Column(db.Integer, nullable=False)

class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    content = db.Column(db.Text, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    hidden = db.Column(db.Boolean, default=False)
    reports = db.relationship('Report', backref='reported_comment', lazy=True, cascade="all, delete-orphan")

class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    content = db.Column(db.Text, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    is_read = db.Column(db.Boolean, default=False)

class Story(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.String(300), nullable=True)
    video_url = db.Column(db.String(300), nullable=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    views = db.relationship('StoryView', backref='story', lazy=True, cascade="all, delete-orphan")

    def get_view_count(self):
        return len(self.views)

class StoryView(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    story_id = db.Column(db.Integer, db.ForeignKey('story.id'), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship('User', backref='story_views', lazy=True)

class Poll(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False, unique=True)
    question = db.Column(db.String(200), nullable=False)
    option1 = db.Column(db.String(100), nullable=False)
    option2 = db.Column(db.String(100), nullable=False)
    votes1 = db.Column(db.Integer, default=0)
    votes2 = db.Column(db.Integer, default=0)
    votes = db.relationship('PollVote', backref='poll', lazy=True, cascade="all, delete-orphan")

    def total_votes(self):
        return self.votes1 + self.votes2

    def get_percentage(self, option):
        total = self.total_votes()
        if total == 0:
            return 0
        if option == 1:
            return round((self.votes1 / total) * 100)
        else:
            return round((self.votes2 / total) * 100)

class PollVote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    poll_id = db.Column(db.Integer, db.ForeignKey('poll.id'), nullable=False)
    choice = db.Column(db.Integer, nullable=False)
    __table_args__ = (db.UniqueConstraint('user_id', 'poll_id', name='_poll_vote_uc'),)
    user = db.relationship('User', backref='poll_votes')

class Bookmark(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'post_id', name='_bookmark_uc'),)
    user = db.relationship('User', backref='bookmarks')
    post = db.relationship('Post', backref='bookmarked_by')

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ============================================================
# HELPERS
# ============================================================
def get_blocked_ids(user):
    blocked = set()
    for b in Block.query.filter_by(blocker_id=user.id).all():
        blocked.add(b.blocked_id)
    for b in Block.query.filter_by(blocked_id=user.id).all():
        blocked.add(b.blocker_id)
    return blocked

def is_blocked(user1, user2):
    if not user1 or not user2:
        return False
    if user1.id == user2.id:
        return False
    return Block.query.filter(
        ((Block.blocker_id == user1.id) & (Block.blocked_id == user2.id)) |
        ((Block.blocker_id == user2.id) & (Block.blocked_id == user1.id))
    ).first() is not None

def auto_hide_post(post):
    report_count = Report.query.filter_by(post_id=post.id, resolved=False, dismissed=False).count()
    if report_count >= 3:
        post.hidden = True
        db.session.commit()
        return True
    return False

def auto_hide_comment(comment):
    report_count = Report.query.filter_by(comment_id=comment.id, resolved=False, dismissed=False).count()
    if report_count >= 3:
        comment.hidden = True
        db.session.commit()
        return True
    return False

def get_user_vote(post_id):
    vote = Vote.query.filter_by(user_id=current_user.id, post_id=post_id).first()
    return vote.value if vote else 0

def get_avatar_url(user, size=40):
    if user and user.profile_pic and user.profile_pic.strip():
        return user.profile_pic.strip()
    else:
        username = user.username if user else 'User'
        return f"https://ui-avatars.com/api/?name={username}&background=8b5cf6&color=fff&size={size}"

def render_badge(user):
    if user.is_founding_member():
        return '⭐ '
    elif user.is_premium:
        return '👑 '
    else:
        return ''

def is_premium_user(user):
    if user.is_founding_member():
        return True
    return user.is_premium

def check_and_expire_trials(user):
    if user.signup_order and user.signup_order <= 100 and user.premium_expiry:
        if user.premium_expiry < datetime.utcnow():
            user.is_premium = False
            db.session.commit()
            return True
    return False

def linkify_hashtags(text):
    def replacer(match):
        tag = match.group(1)
        return f'<a href="/hashtag/{tag}" class="hashtag-link">#{tag}</a>'
    return re.sub(r'#(\w+)', replacer, text)

def get_unread_count():
    if current_user.is_authenticated:
        blocked_ids = get_blocked_ids(current_user)
        query = Message.query.filter_by(receiver_id=current_user.id, is_read=False)
        if blocked_ids:
            query = query.filter(~Message.sender_id.in_(blocked_ids))
        return query.count()
    return 0

def get_notification_count():
    if current_user.is_authenticated:
        blocked_ids = get_blocked_ids(current_user)
        query = Notification.query.filter_by(user_id=current_user.id, is_read=False)
        if blocked_ids:
            query = query.filter(~Notification.actor_id.in_(blocked_ids))
        return query.count()
    return 0

def create_notification(user_id, actor_id, type, post_id=None, comment_id=None):
    if user_id == actor_id:
        return
    if is_blocked(User.query.get(actor_id), User.query.get(user_id)):
        return
    notif = Notification(user_id=user_id, actor_id=actor_id, type=type, post_id=post_id, comment_id=comment_id)
    db.session.add(notif)
    db.session.commit()
    socketio.emit('new_notification', {
        'user_id': user_id,
        'actor_username': User.query.get(actor_id).username,
        'type': type,
        'post_id': post_id
    }, room=f"user_{user_id}")

def delete_expired_stories():
    expiry_time = datetime.utcnow() - timedelta(hours=24)
    expired = Story.query.filter(Story.timestamp < expiry_time).all()
    for story in expired:
        if story.image_url:
            try:
                filepath = story.image_url.lstrip('/')
                if os.path.exists(filepath):
                    os.remove(filepath)
            except:
                pass
        if story.video_url:
            try:
                filepath = story.video_url.lstrip('/')
                if os.path.exists(filepath):
                    os.remove(filepath)
            except:
                pass
        db.session.delete(story)
    if expired:
        db.session.commit()

def is_bookmarked(user, post):
    return Bookmark.query.filter_by(user_id=user.id, post_id=post.id).first() is not None

def toggle_bookmark(user, post):
    existing = Bookmark.query.filter_by(user_id=user.id, post_id=post.id).first()
    if existing:
        db.session.delete(existing)
        db.session.commit()
        return False
    else:
        new = Bookmark(user_id=user.id, post_id=post.id)
        db.session.add(new)
        db.session.commit()
        return True

# ============================================================
# SOCKETIO EVENTS
# ============================================================
@socketio.on('connect')
def handle_connect():
    if current_user.is_authenticated:
        join_room(f"user_{current_user.id}")
        unread = get_unread_count()
        emit('unread_count', {'count': unread})

@socketio.on('disconnect')
def handle_disconnect():
    if current_user.is_authenticated:
        leave_room(f"user_{current_user.id}")

@socketio.on('send_message')
def handle_send_message(data):
    if not current_user.is_authenticated:
        return
    receiver_id = data.get('receiver_id')
    content = data.get('content', '').strip()
    if not content:
        return
    receiver = User.query.get(receiver_id)
    if not receiver or is_blocked(current_user, receiver):
        return
    
    msg = Message(content=content, sender_id=current_user.id, receiver_id=receiver.id)
    db.session.add(msg)
    db.session.commit()
    
    socketio.emit('new_message', {
        'sender_id': current_user.id,
        'sender_username': current_user.username,
        'sender_avatar': get_avatar_url(current_user, 24),
        'content': content,
        'timestamp': msg.timestamp.strftime('%I:%M %p'),
        'message_id': msg.id
    }, room=f"user_{receiver.id}")
    
    socketio.emit('message_sent', {
        'receiver_id': receiver.id,
        'content': content,
        'timestamp': msg.timestamp.strftime('%I:%M %p'),
        'message_id': msg.id
    }, room=f"user_{current_user.id}")

@socketio.on('typing')
def handle_typing(data):
    if not current_user.is_authenticated:
        return
    receiver_id = data.get('receiver_id')
    is_typing = data.get('typing', False)
    receiver = User.query.get(receiver_id)
    if not receiver or is_blocked(current_user, receiver):
        return
    socketio.emit('user_typing', {
        'sender_id': current_user.id,
        'typing': is_typing
    }, room=f"user_{receiver.id}")

# ============================================================
# HTML HELPERS
# ============================================================
def get_base_head(title):
    unread_messages = get_unread_count() if current_user.is_authenticated else 0
    unread_notifs = get_notification_count() if current_user.is_authenticated else 0
    notif_badge = f'<span class="badge bg-danger rounded-pill" style="font-size:0.5rem;position:absolute;top:-4px;right:-8px;">{unread_notifs}</span>' if unread_notifs > 0 else ''
    username = current_user.username if current_user.is_authenticated else ''
    admin_link = '<a href="/admin/reports" class="text-decoration-none text-danger me-2" style="font-size:1.2rem;" title="Admin Panel"><i class="bi bi-shield-lock"></i></a>' if current_user.is_authenticated and current_user.is_owner else ''
    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Nexus Pulse - {title}</title>
        <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
        <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.0/font/bootstrap-icons.css">
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&display=swap" rel="stylesheet">
        <script src="https://cdn.socket.io/4.7.2/socket.io.min.js"></script>
        <style>
            :root {{
                --bg-primary: #0a0618;
                --bg-secondary: #15102b;
                --glass-bg: rgba(255, 255, 255, 0.05);
                --glass-border: rgba(255, 255, 255, 0.08);
                --text-primary: #f0edff;
                --text-secondary: #a09bcb;
                --accent: #8b5cf6;
                --accent-glow: #6d28d9;
                --gold: #fbbf24;
                --shadow: 0 8px 32px rgba(0,0,0,0.5);
                --radius: 20px;
            }}
            html.dark-mode {{
                --bg-primary: #0a0618;
                --bg-secondary: #15102b;
                --glass-bg: rgba(255, 255, 255, 0.04);
                --glass-border: rgba(255, 255, 255, 0.06);
                --text-primary: #f0edff;
                --text-secondary: #a09bcb;
                --shadow: 0 8px 32px rgba(0,0,0,0.7);
            }}
            body {{
                background: radial-gradient(ellipse at top left, #1a0b3a, #0a0618);
                color: var(--text-primary);
                font-family: 'Inter', -apple-system, sans-serif;
                min-height: 100vh;
                padding-top: 65px;
                padding-bottom: 80px;
                -webkit-font-smoothing: antialiased;
                background-attachment: fixed;
            }}
            ::-webkit-scrollbar {{ width: 6px; }}
            ::-webkit-scrollbar-track {{ background: var(--bg-primary); }}
            ::-webkit-scrollbar-thumb {{ background: var(--accent); border-radius: 10px; }}
            
            .app-top-nav {{
                background: rgba(10, 6, 24, 0.8);
                backdrop-filter: blur(16px);
                -webkit-backdrop-filter: blur(16px);
                border-bottom: 1px solid var(--glass-border);
                padding: 10px 16px;
                position: fixed;
                top: 0;
                left: 0;
                right: 0;
                z-index: 999;
            }}
            .app-top-nav .brand {{
                font-weight: 900;
                font-size: 1.4rem;
                color: #fff;
                text-decoration: none;
                letter-spacing: -0.5px;
                display: flex;
                align-items: center;
                gap: 8px;
            }}
            .app-top-nav .brand i {{
                color: var(--accent);
                font-size: 1.6rem;
                animation: pulse-icon 2s infinite;
            }}
            @keyframes pulse-icon {{
                0% {{ text-shadow: 0 0 10px var(--accent); }}
                50% {{ text-shadow: 0 0 30px var(--accent-glow), 0 0 60px var(--accent); }}
                100% {{ text-shadow: 0 0 10px var(--accent); }}
            }}
            .app-bottom-nav {{
                background: rgba(10, 6, 24, 0.8);
                backdrop-filter: blur(16px);
                -webkit-backdrop-filter: blur(16px);
                border-top: 1px solid var(--glass-border);
                position: fixed;
                bottom: 0;
                left: 0;
                right: 0;
                display: flex;
                justify-content: space-around;
                align-items: center;
                padding: 6px 0 env(safe-area-inset-bottom);
                height: 70px;
                z-index: 999;
            }}
            .bottom-nav-item {{
                display: flex;
                flex-direction: column;
                align-items: center;
                text-decoration: none;
                color: var(--text-secondary);
                font-size: 0.6rem;
                font-weight: 500;
                gap: 2px;
                padding: 4px 12px;
                border-radius: 20px;
                min-width: 50px;
                position: relative;
                transition: 0.3s;
            }}
            .bottom-nav-item i {{ font-size: 1.5rem; transition: 0.3s; }}
            .bottom-nav-item.active {{ color: var(--accent); }}
            .bottom-nav-item.active i {{ text-shadow: 0 0 20px var(--accent-glow); }}
            .bottom-nav-item:hover {{ color: var(--accent); }}
            
            .glass-card {{
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                -webkit-backdrop-filter: blur(12px);
                border: 1px solid var(--glass-border);
                border-radius: var(--radius);
                box-shadow: var(--shadow);
                transition: all 0.3s ease;
                overflow: hidden;
            }}
            .glass-card:hover {{
                border-color: rgba(139, 92, 246, 0.3);
                box-shadow: 0 8px 40px rgba(139, 92, 246, 0.1);
            }}
            
            .composer-wrapper {{
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                -webkit-backdrop-filter: blur(12px);
                border: 1px solid var(--glass-border);
                border-radius: var(--radius);
                padding: 12px 16px;
                margin-bottom: 12px;
                position: sticky;
                top: 65px;
                z-index: 100;
            }}
            .composer-input {{
                background: rgba(0,0,0,0.3) !important;
                border: 1px solid var(--glass-border) !important;
                border-radius: 30px !important;
                color: #fff !important;
                padding: 10px 18px !important;
                font-size: 0.95rem !important;
                flex: 1;
            }}
            .composer-input:focus {{
                border-color: var(--accent) !important;
                box-shadow: 0 0 0 3px rgba(139, 92, 246, 0.2) !important;
            }}
            
            .feed-post {{
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                -webkit-backdrop-filter: blur(12px);
                border: 1px solid var(--glass-border);
                border-radius: var(--radius);
                padding: 14px 16px;
                margin-bottom: 12px;
                transition: 0.3s;
            }}
            .feed-post:hover {{
                border-color: rgba(139, 92, 246, 0.3);
                box-shadow: 0 4px 30px rgba(139, 92, 246, 0.08);
            }}
            
            .post-avatar {{
                width: 40px;
                height: 40px;
                border-radius: 50%;
                border: 2px solid var(--accent);
                object-fit: cover;
                flex-shrink: 0;
                background: var(--bg-primary);
            }}
            .post-username {{
                font-weight: 700;
                color: #fff;
                font-size: 0.95rem;
            }}
            .post-timestamp {{
                color: var(--text-secondary);
                font-size: 0.75rem;
            }}
            .post-content {{
                color: var(--text-primary);
                font-size: 0.95rem;
                line-height: 1.6;
                margin: 6px 0 10px 0;
                white-space: pre-wrap;
                word-break: break-word;
            }}
            .post-content a {{
                color: var(--accent);
                text-decoration: none;
            }}
            .post-content a:hover {{
                text-decoration: underline;
            }}
            
            .action-btn {{
                display: inline-flex;
                align-items: center;
                gap: 4px;
                color: var(--text-secondary);
                font-size: 0.85rem;
                padding: 4px 10px;
                border-radius: 20px;
                transition: 0.3s;
                cursor: pointer;
                background: transparent;
                border: none;
            }}
            .action-btn:hover {{
                background: rgba(139, 92, 246, 0.15);
                color: var(--accent);
            }}
            .action-btn .icon {{ font-size: 1.2rem; }}
            .action-btn .count {{ font-weight: 500; min-width: 16px; text-align: center; }}
            .vote-up-active {{ color: #22c55e !important; }}
            .vote-down-active {{ color: #ef4444 !important; }}
            
            .hashtag-link {{
                display: inline-block;
                background: rgba(139, 92, 246, 0.15);
                padding: 2px 12px;
                border-radius: 50px;
                font-size: 0.75rem;
                font-weight: 600;
                color: var(--accent);
                margin-right: 4px;
                margin-top: 4px;
                text-decoration: none;
                border: 1px solid rgba(139, 92, 246, 0.2);
                transition: 0.3s;
            }}
            .hashtag-link:hover {{
                background: var(--accent);
                color: #fff;
                border-color: var(--accent);
            }}
            
            .story-row {{
                display: flex;
                gap: 14px;
                padding: 10px 16px;
                overflow-x: auto;
                white-space: nowrap;
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                border-radius: var(--radius);
                border: 1px solid var(--glass-border);
                margin-bottom: 12px;
            }}
            .story-avatar {{
                width: 62px;
                height: 62px;
                border-radius: 50%;
                padding: 2px;
                border: 2px solid var(--accent);
                cursor: pointer;
                transition: 0.2s;
            }}
            .story-avatar:hover {{
                transform: scale(1.05);
                box-shadow: 0 0 20px rgba(139,92,246,0.3);
            }}
            .story-avatar img {{
                width: 100%;
                height: 100%;
                border-radius: 50%;
                object-fit: cover;
            }}
            .story-username {{
                font-size: 0.6rem;
                color: var(--text-secondary);
                display: block;
                overflow: hidden;
                text-overflow: ellipsis;
                max-width: 62px;
                text-align: center;
            }}
            
            .profile-header {{
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                border-radius: var(--radius);
                border: 1px solid var(--glass-border);
                padding: 24px 20px;
                text-align: center;
                margin-bottom: 12px;
            }}
            .profile-avatar {{
                width: 90px;
                height: 90px;
                border-radius: 50%;
                border: 3px solid var(--accent);
                object-fit: cover;
                box-shadow: 0 0 40px rgba(139,92,246,0.2);
            }}
            .profile-stats {{
                display: flex;
                justify-content: center;
                gap: 32px;
                margin-top: 12px;
            }}
            .profile-stat .number {{
                font-weight: 700;
                font-size: 1.2rem;
                color: #fff;
                display: block;
            }}
            .profile-stat .label {{
                font-size: 0.7rem;
                color: var(--text-secondary);
            }}
            
            .pulse-level {{
                display: inline-block;
                background: var(--accent);
                color: #fff;
                padding: 2px 14px;
                border-radius: 50px;
                font-size: 0.7rem;
                font-weight: 700;
                text-transform: uppercase;
                letter-spacing: 0.5px;
            }}
            
            .founding-banner {{
                background: linear-gradient(135deg, #fbbf24, #f59e0b);
                color: #0f0a1a;
                padding: 12px 16px;
                border-radius: var(--radius);
                margin-bottom: 12px;
                font-weight: 600;
                display: flex;
                align-items: center;
                gap: 10px;
                border: 1px solid #f59e0b;
                box-shadow: 0 2px 20px rgba(245, 158, 11, 0.2);
            }}
            
            .settings-card {{
                background: var(--glass-bg);
                backdrop-filter: blur(12px);
                border: 1px solid var(--glass-border);
                border-radius: var(--radius);
                padding: 24px;
                margin-bottom: 12px;
            }}
            
            .chat-message {{
                max-width: 80%;
                padding: 10px 16px;
                border-radius: 18px;
                margin-bottom: 6px;
                word-break: break-word;
                font-size: 0.95rem;
                background: var(--glass-bg);
                backdrop-filter: blur(8px);
                border: 1px solid var(--glass-border);
            }}
            .chat-message.sent {{
                background: var(--accent);
                color: #fff;
                align-self: flex-end;
                border-bottom-right-radius: 4px;
                border: none;
            }}
            .chat-message.received {{
                background: rgba(255,255,255,0.05);
                color: var(--text-primary);
                align-self: flex-start;
                border-bottom-left-radius: 4px;
            }}
            
            .inbox-item {{
                display: flex;
                align-items: center;
                gap: 12px;
                padding: 12px 16px;
                border-bottom: 1px solid var(--glass-border);
                text-decoration: none;
                color: var(--text-primary);
                transition: 0.2s;
                background: transparent;
            }}
            .inbox-item:hover {{
                background: rgba(255,255,255,0.03);
            }}
            
            .lb-item {{
                background: var(--glass-bg);
                backdrop-filter: blur(8px);
                border: 1px solid var(--glass-border);
                border-radius: var(--radius);
                padding: 12px 16px;
                margin-bottom: 8px;
                display: flex;
                align-items: center;
                gap: 12px;
            }}
            
            .toast-container {{
                position: fixed;
                top: 80px;
                right: 16px;
                z-index: 9999;
                max-width: 320px;
            }}
            .toast-custom {{
                background: rgba(10, 6, 24, 0.9);
                backdrop-filter: blur(12px);
                border: 1px solid var(--glass-border);
                border-radius: 12px;
                padding: 12px 18px;
                margin-bottom: 8px;
                box-shadow: 0 10px 30px rgba(0,0,0,0.5);
                transform: translateX(120%);
                opacity: 0;
                transition: all 0.4s cubic-bezier(0.34, 1.56, 0.64, 1);
                color: #fff;
                font-size: 0.9rem;
            }}
            .toast-custom.show {{
                transform: translateX(0);
                opacity: 1;
            }}
            .toast-custom.success {{
                border-left: 4px solid #22c55e;
            }}
            .toast-custom.error {{
                border-left: 4px solid #ef4444;
            }}
            .toast-custom.info {{
                border-left: 4px solid var(--accent);
            }}
            
            .app-container {{
                max-width: 600px;
                margin: 0 auto;
                padding: 0 12px;
            }}
            
            .img-fluid-post {{
                max-width: 100%;
                border-radius: 12px;
                margin-top: 8px;
                max-height: 400px;
                border: 1px solid var(--glass-border);
            }}
            .video-fluid-post {{
                width: 100%;
                border-radius: 12px;
                margin-top: 8px;
                border: 1px solid var(--glass-border);
                background: #000;
            }}
            
            .btn-primary {{
                background: linear-gradient(135deg, var(--accent), #6d28d9);
                border: none;
                border-radius: 30px;
                padding: 8px 20px;
                font-weight: 600;
                color: #fff;
                transition: 0.3s;
            }}
            .btn-primary:hover {{
                transform: scale(1.02);
                box-shadow: 0 4px 20px rgba(139, 92, 246, 0.4);
            }}
            .btn-gold {{
                background: linear-gradient(135deg, #fbbf24, #f59e0b);
                border: none;
                border-radius: 30px;
                padding: 10px 30px;
                font-weight: 700;
                color: #0f0a1a;
                transition: 0.3s;
            }}
            .btn-gold:hover {{
                transform: scale(1.02);
                box-shadow: 0 4px 20px rgba(245, 158, 11, 0.4);
            }}
            
            .btn-outline-secondary {{
                background: rgba(255,255,255,0.05);
                border: 1px solid var(--glass-border);
                color: var(--text-secondary);
                border-radius: 30px;
                transition: 0.3s;
            }}
            .btn-outline-secondary:hover {{
                background: rgba(255,255,255,0.1);
                color: #fff;
            }}
            
            .comment-item {{
                display: flex;
                gap: 8px;
                margin-bottom: 8px;
            }}
            .comment-avatar {{
                width: 28px;
                height: 28px;
                border-radius: 50%;
                object-fit: cover;
                flex-shrink: 0;
                border: 1px solid var(--glass-border);
            }}
            .comment-body {{ flex: 1; }}
            .comment-username {{
                font-weight: 600;
                font-size: 0.8rem;
                color: #fff;
            }}
            .comment-time {{
                font-size: 0.65rem;
                color: var(--text-secondary);
                margin-left: 6px;
            }}
            .comment-text {{
                font-size: 0.9rem;
                color: var(--text-primary);
                margin-bottom: 2px;
            }}
            
            .notification-item {{
                padding: 10px 16px;
                border-bottom: 1px solid var(--glass-border);
                transition: 0.2s;
                background: rgba(255,255,255,0.02);
                border-left: 3px solid transparent;
            }}
            .notification-item.unread {{
                background: rgba(139, 92, 246, 0.08);
                border-left-color: var(--accent);
            }}
            .notification-item:hover {{
                background: rgba(255,255,255,0.05);
            }}
            
            .poll-container {{
                background: rgba(0,0,0,0.2);
                border-radius: 12px;
                padding: 12px 16px;
                margin-top: 8px;
                border: 1px solid var(--glass-border);
            }}
            .poll-option {{
                cursor: pointer;
                padding: 8px 12px;
                border-radius: 10px;
                margin-bottom: 6px;
                transition: 0.3s;
                border: 1px solid transparent;
                position: relative;
                overflow: hidden;
                background: rgba(255,255,255,0.03);
            }}
            .poll-option:hover {{
                background: rgba(139,92,246,0.1);
                border-color: var(--accent);
            }}
            .poll-option.voted {{
                border-color: var(--accent);
                background: rgba(139,92,246,0.15);
            }}
            .poll-option .bar {{
                position: absolute;
                left: 0;
                top: 0;
                height: 100%;
                background: rgba(139,92,246,0.15);
                border-radius: 10px;
                transition: width 0.6s ease;
                width: 0%;
            }}
            .poll-option .bar.winner {{
                background: rgba(34,197,94,0.2);
            }}
            .poll-option .label {{
                position: relative;
                z-index: 2;
                display: flex;
                justify-content: space-between;
                font-size: 0.9rem;
            }}
            .poll-vote-btn {{
                padding: 4px 14px;
                border-radius: 50px;
                font-size: 0.7rem;
                font-weight: 600;
                border: none;
                background: var(--accent);
                color: #fff;
                cursor: pointer;
                transition: 0.3s;
            }}
            .poll-vote-btn:hover {{
                transform: scale(1.05);
            }}
            .poll-vote-btn:disabled {{
                opacity: 0.5;
                cursor: not-allowed;
                transform: none;
            }}
            
            .poll-composer-toggle {{
                cursor: pointer;
                color: var(--text-secondary);
                padding: 4px 12px;
                border-radius: 30px;
                border: 1px solid var(--glass-border);
                background: transparent;
                font-size: 0.8rem;
                transition: 0.3s;
            }}
            .poll-composer-toggle:hover {{
                background: rgba(139,92,246,0.1);
                color: var(--accent);
                border-color: var(--accent);
            }}
            .poll-composer-toggle.active {{
                background: var(--accent);
                color: #fff;
                border-color: var(--accent);
            }}
            .poll-inputs {{
                display: none;
                margin-top: 8px;
                gap: 6px;
            }}
            .poll-inputs.show {{
                display: flex;
                flex-wrap: wrap;
            }}
            .poll-inputs input {{
                flex: 1;
                min-width: 120px;
                padding: 6px 12px;
                border-radius: 30px;
                border: 1px solid var(--glass-border);
                background: rgba(0,0,0,0.3);
                color: #fff;
                font-size: 0.85rem;
            }}
            .poll-inputs input::placeholder {{
                color: var(--text-secondary);
            }}
            
            .report-item {{
                background: rgba(255,255,255,0.03);
                border-left: 3px solid #ef4444;
                padding: 12px 16px;
                margin-bottom: 12px;
                border-radius: 12px;
            }}
            .report-item.resolved {{
                border-left-color: #22c55e;
                opacity: 0.6;
            }}
            .report-item.dismissed {{
                border-left-color: #6b7280;
                opacity: 0.5;
            }}
            
            .typing-indicator {{
                color: var(--text-secondary);
                font-size: 0.8rem;
                font-style: italic;
                margin-top: 4px;
            }}
            
            @media (max-width: 640px) {{
                body {{ padding: 60px 0 75px 0; }}
                .app-container {{ padding: 0 8px; }}
                .app-top-nav .brand {{ font-size: 1.1rem; }}
                .app-top-nav input[type="text"] {{ width: 80px !important; }}
                .poll-inputs input {{ min-width: 80px; }}
            }}
        </style>
    </head>
    <body>
        <nav class="app-top-nav">
            <div class="d-flex justify-content-between align-items-center w-100" style="max-width:600px;margin:0 auto;">
                <a class="brand" href="/"><i class="bi bi-heart-pulse"></i> Nexus Pulse</a>
                <div class="d-flex align-items-center">
                    <form action="/search" method="GET" class="d-flex me-2" style="position:relative;">
                        <input type="text" name="q" class="form-control form-control-sm" placeholder="Search..." style="background:rgba(255,255,255,0.05);border:1px solid var(--glass-border);color:#fff;border-radius:50px;padding:4px 12px;width:120px;font-size:0.8rem;">
                        <button type="submit" style="position:absolute;right:4px;top:50%;transform:translateY(-50%);background:transparent;border:none;color:var(--text-secondary);padding:0 6px;"><i class="bi bi-search"></i></button>
                    </form>
                    {admin_link}
                    <a href="/notifications" class="text-decoration-none text-secondary me-2" style="font-size:1.2rem; position:relative;" title="Notifications">
                        <i class="bi bi-bell"></i>
                        {notif_badge}
                    </a>
                    <a href="/settings" class="text-decoration-none text-secondary me-2" style="font-size:1.2rem;" title="Settings">
                        <i class="bi bi-gear"></i>
                    </a>
                    <button class="theme-toggle-btn me-2" onclick="toggleTheme()" id="themeToggle" style="background:transparent;border:none;color:var(--text-secondary);font-size:1.2rem;padding:4px 8px;">
                        <i id="theme-icon" class="bi bi-moon-fill"></i>
                    </button>
                    <span class="text-secondary" style="font-weight:500;font-size:0.9rem;">@{username}</span>
                </div>
            </div>
        </nav>
        <div class="toast-container" id="toastContainer"></div>
        <div class="app-container">
    """

def get_base_foot():
    unread_messages = get_unread_count() if current_user.is_authenticated else 0
    msg_badge = f'<span class="badge bg-danger rounded-pill" style="font-size:0.5rem;position:absolute;top:-4px;right:-8px;">{unread_messages}</span>' if unread_messages > 0 else ''
    return f"""
        </div>
        <nav class="app-bottom-nav">
            <a href="/" class="bottom-nav-item active" id="nav-home"><i class="bi bi-house-fill"></i><span>Home</span></a>
            <a href="/leaderboard" class="bottom-nav-item" id="nav-leaderboard"><i class="bi bi-trophy"></i><span>Top</span></a>
            <a href="/premium" class="bottom-nav-item" id="nav-premium"><i class="bi bi-gem"></i><span>Premium</span></a>
            <a href="/inbox" class="bottom-nav-item" id="nav-inbox" style="position:relative;">
                <i class="bi bi-envelope"></i>
                {msg_badge}
                <span>Messages</span>
            </a>
            <a href="/profile" class="bottom-nav-item" id="nav-profile"><i class="bi bi-person"></i><span>Profile</span></a>
        </nav>
        <script>
            var socket = io();
            socket.on('connect', function() {{
                console.log('Socket connected');
            }});
            socket.on('disconnect', function() {{
                console.log('Socket disconnected');
            }});
            socket.on('new_notification', function(data) {{
                var badge = document.querySelector('.app-top-nav .bi-bell').parentElement.querySelector('.badge');
                if (badge) {{
                    var count = parseInt(badge.textContent) || 0;
                    badge.textContent = count + 1;
                }} else {{
                    var newBadge = document.createElement('span');
                    newBadge.className = 'badge bg-danger rounded-pill';
                    newBadge.style.cssText = 'font-size:0.5rem;position:absolute;top:-4px;right:-8px;';
                    newBadge.textContent = '1';
                    document.querySelector('.app-top-nav .bi-bell').parentElement.appendChild(newBadge);
                }}
                showToast('🔔 New notification from @' + data.actor_username, 'info');
            }});
            socket.on('new_message', function(data) {{
                var chatContainer = document.querySelector('.chat-container');
                if (chatContainer) {{
                    var currentChatUserId = chatContainer.dataset.userId;
                    if (currentChatUserId == data.sender_id) {{
                        var msgDiv = document.createElement('div');
                        msgDiv.className = 'chat-message received';
                        msgDiv.style.alignSelf = 'flex-start';
                        msgDiv.innerHTML = data.content + '<span class="time">' + data.timestamp + '</span>';
                        chatContainer.appendChild(msgDiv);
                        chatContainer.scrollTop = chatContainer.scrollHeight;
                    }}
                }}
                var badge = document.querySelector('#nav-inbox .badge');
                if (badge) {{
                    var count = parseInt(badge.textContent) || 0;
                    badge.textContent = count + 1;
                }} else {{
                    var newBadge = document.createElement('span');
                    newBadge.className = 'badge bg-danger rounded-pill';
                    newBadge.style.cssText = 'font-size:0.5rem;position:absolute;top:-4px;right:-8px;';
                    newBadge.textContent = '1';
                    document.getElementById('nav-inbox').appendChild(newBadge);
                }}
            }});
            socket.on('message_sent', function(data) {{
                var chatContainer = document.querySelector('.chat-container');
                if (chatContainer) {{
                    var currentChatUserId = chatContainer.dataset.userId;
                    if (currentChatUserId == data.receiver_id) {{
                        var msgDiv = document.createElement('div');
                        msgDiv.className = 'chat-message sent';
                        msgDiv.style.alignSelf = 'flex-end';
                        msgDiv.innerHTML = data.content + '<span class="time">' + data.timestamp + '</span>';
                        chatContainer.appendChild(msgDiv);
                        chatContainer.scrollTop = chatContainer.scrollHeight;
                    }}
                }}
            }});
            socket.on('user_typing', function(data) {{
                var typingDiv = document.getElementById('typing-indicator');
                if (data.typing) {{
                    if (typingDiv) typingDiv.textContent = 'Typing...';
                }} else {{
                    if (typingDiv) typingDiv.textContent = '';
                }}
            }});
            function sendTyping(receiverId, isTyping) {{
                socket.emit('typing', {{
                    receiver_id: receiverId,
                    typing: isTyping
                }});
            }}
            document.addEventListener('DOMContentLoaded', function() {{
                const path = window.location.pathname;
                const navMap = {{'/':'nav-home','/leaderboard':'nav-leaderboard','/premium':'nav-premium','/profile':'nav-profile','/inbox':'nav-inbox','/notifications':'nav-home','/search':'nav-home','/admin/reports':'nav-home'}};
                const activeId = navMap[path] || 'nav-home';
                document.querySelectorAll('.bottom-nav-item').forEach(el => el.classList.remove('active'));
                const activeEl = document.getElementById(activeId);
                if (activeEl) activeEl.classList.add('active');
                const theme = localStorage.getItem('theme');
                const icon = document.getElementById('theme-icon');
                if (theme === 'dark') {{
                    document.documentElement.classList.add('dark-mode');
                    if(icon) icon.className = 'bi bi-sun-fill';
                }} else {{
                    if(icon) icon.className = 'bi bi-moon-fill';
                }}
                document.querySelectorAll('.flash-message').forEach(f => showToast(f.dataset.message, f.dataset.category));
                
                var chatForm = document.getElementById('chatForm');
                if (chatForm) {{
                    var receiverId = chatForm.dataset.receiverId;
                    var inputField = chatForm.querySelector('input[name="content"]');
                    var typingTimeout;
                    chatForm.addEventListener('submit', function(e) {{
                        e.preventDefault();
                        var content = inputField.value.trim();
                        if (!content) return;
                        socket.emit('send_message', {{
                            receiver_id: parseInt(receiverId),
                            content: content
                        }});
                        inputField.value = '';
                    }});
                    inputField.addEventListener('input', function() {{
                        clearTimeout(typingTimeout);
                        sendTyping(receiverId, true);
                        typingTimeout = setTimeout(function() {{
                            sendTyping(receiverId, false);
                        }}, 1000);
                    }});
                    inputField.addEventListener('blur', function() {{
                        sendTyping(receiverId, false);
                    }});
                }}
            }});
            function toggleTheme() {{
                const html = document.documentElement;
                html.classList.toggle('dark-mode');
                const icon = document.getElementById('theme-icon');
                if (html.classList.contains('dark-mode')) {{
                    icon.className = 'bi bi-sun-fill';
                    localStorage.setItem('theme', 'dark');
                }} else {{
                    icon.className = 'bi bi-moon-fill';
                    localStorage.setItem('theme', 'light');
                }}
            }}
            function showToast(message, category = 'info') {{
                const container = document.getElementById('toastContainer');
                if (!container) return;
                const toast = document.createElement('div');
                toast.className = `toast-custom ${{category}}`;
                toast.textContent = message;
                container.appendChild(toast);
                setTimeout(() => toast.classList.add('show'), 10);
                setTimeout(() => {{ toast.classList.remove('show'); setTimeout(() => toast.remove(), 500); }}, 3500);
            }}
            setInterval(function() {{
                fetch('/unread_count')
                    .then(res => res.json())
                    .then(data => {{
                        const badge = document.querySelector('#nav-inbox .badge');
                        if (data.count > 0) {{
                            if (badge) {{
                                badge.textContent = data.count;
                            }} else {{
                                const newBadge = document.createElement('span');
                                newBadge.className = 'badge bg-danger rounded-pill';
                                newBadge.style.cssText = 'font-size:0.5rem;position:absolute;top:-4px;right:-8px;';
                                newBadge.textContent = data.count;
                                document.getElementById('nav-inbox').appendChild(newBadge);
                            }}
                        }} else {{
                            if (badge) badge.remove();
                        }}
                    }})
                    .catch(() => {{}});
            }}, 10000);
            setInterval(function() {{
                fetch('/unread_notifications')
                    .then(res => res.json())
                    .then(data => {{
                        const badge = document.querySelector('.app-top-nav .bi-bell').parentElement.querySelector('.badge');
                        if (data.count > 0) {{
                            if (badge) {{
                                badge.textContent = data.count;
                            }} else {{
                                const newBadge = document.createElement('span');
                                newBadge.className = 'badge bg-danger rounded-pill';
                                newBadge.style.cssText = 'font-size:0.5rem;position:absolute;top:-4px;right:-8px;';
                                newBadge.textContent = data.count;
                                document.querySelector('.app-top-nav .bi-bell').parentElement.appendChild(newBadge);
                            }}
                        }} else {{
                            if (badge) badge.remove();
                        }}
                    }})
                    .catch(() => {{}});
            }}, 10000);
            function toggleBookmark(postId) {{
                fetch('/bookmark/' + postId)
                    .then(res => res.json())
                    .then(data => {{
                        const icon = document.querySelector('#bookmark-' + postId + ' i');
                        if (data.bookmarked) {{
                            icon.className = 'bi bi-bookmark-fill';
                            icon.style.color = 'var(--accent)';
                            showToast('📌 Post saved!', 'success');
                        }} else {{
                            icon.className = 'bi bi-bookmark';
                            icon.style.color = 'var(--text-secondary)';
                            showToast('Removed from saved.', 'info');
                        }}
                    }});
            }}
            function reportPost(postId) {{
                const reason = prompt('Why are you reporting this post? (Spam, Harassment, etc.)');
                if (reason && reason.trim()) {{
                    fetch('/report/post/' + postId, {{
                        method: 'POST',
                        headers: {{'Content-Type': 'application/json'}},
                        body: JSON.stringify({{reason: reason.trim()}})
                    }})
                    .then(res => res.json())
                    .then(data => {{
                        if (data.success) {{
                            showToast('✅ Post reported. Thank you!', 'success');
                        }} else {{
                            showToast(data.error || 'Error reporting.', 'error');
                        }}
                    }})
                    .catch(() => showToast('Error reporting.', 'error'));
                }}
            }}
            function reportComment(commentId) {{
                const reason = prompt('Why are you reporting this comment? (Spam, Harassment, etc.)');
                if (reason && reason.trim()) {{
                    fetch('/report/comment/' + commentId, {{
                        method: 'POST',
                        headers: {{'Content-Type': 'application/json'}},
                        body: JSON.stringify({{reason: reason.trim()}})
                    }})
                    .then(res => res.json())
                    .then(data => {{
                        if (data.success) {{
                            showToast('✅ Comment reported. Thank you!', 'success');
                        }} else {{
                            showToast(data.error || 'Error reporting.', 'error');
                        }}
                    }})
                    .catch(() => showToast('Error reporting.', 'error'));
                }}
            }}
        </script>
        <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/js/bootstrap.bundle.min.js"></script>
    </body>
    </html>
    """

# ============================================================
# ROUTES
# ============================================================

# --- Search ---
@app.route('/search')
@login_required
def search():
    q = request.args.get('q', '').strip()
    if not q:
        return redirect(url_for('home'))
    users = User.query.filter(User.username.contains(q)).limit(10).all()
    hashtags = Hashtag.query.filter(Hashtag.name.contains(q.lower())).limit(10).all()
    posts = Post.query.filter(Post.content.contains(q), Post.hidden == False).order_by(Post.timestamp.desc()).limit(20).all()
    blocked_ids = get_blocked_ids(current_user)
    users = [u for u in users if u.id not in blocked_ids]
    posts = [p for p in posts if p.user_id not in blocked_ids]
    html = get_base_head("Search Results")
    html += f'<div class="p-3"><h5>🔍 Results for "{q}"</h5>'
    if users:
        html += '<h6 class="mt-3">👤 Users</h6>'
        for user in users:
            avatar = get_avatar_url(user)
            badge = render_badge(user)
            html += f'<div class="lb-item"><img src="{avatar}" class="post-avatar" style="width:32px;height:32px;"><a href="/profile/{user.id}" class="text-decoration-none text-light fw-semibold">{badge}{user.username}</a></div>'
    if hashtags:
        html += '<h6 class="mt-3"># Hashtags</h6>'
        for tag in hashtags:
            html += f'<div class="lb-item"><span>#<a href="/hashtag/{tag.name}" class="text-decoration-none text-light fw-semibold">{tag.name}</a></span></div>'
    if posts:
        html += '<h6 class="mt-3">📝 Posts</h6>'
        for post in posts:
            avatar = get_avatar_url(post.author)
            badge = render_badge(post.author)
            linked = linkify_hashtags(post.content[:150] + ('...' if len(post.content) > 150 else ''))
            html += f'<div class="feed-post"><div class="d-flex gap-2"><img src="{avatar}" class="post-avatar" style="width:32px;height:32px;"><div><span class="post-username">{badge}{post.author.username}</span><span class="post-timestamp"> · {post.timestamp.strftime("%b %d")}</span><div class="post-content">{linked}</div></div></div></div>'
    if not users and not hashtags and not posts:
        html += '<p class="text-secondary mt-3">No results found. Try a different keyword.</p>'
    html += '</div>' + get_base_foot()
    return html

# --- Moderation ---
@app.route('/report/post/<int:post_id>', methods=['POST'])
@login_required
def report_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author.id == current_user.id:
        return jsonify({"error": "You cannot report your own post!"}), 400
    if is_blocked(current_user, post.author):
        return jsonify({"error": "You cannot report this user."}), 400
    data = request.get_json()
    reason = data.get('reason', '').strip()
    if not reason:
        return jsonify({"error": "Please provide a reason."}), 400
    existing = Report.query.filter_by(user_id=current_user.id, post_id=post.id).first()
    if existing:
        return jsonify({"error": "You already reported this post."}), 400
    new_report = Report(user_id=current_user.id, post_id=post.id, reason=reason)
    db.session.add(new_report)
    db.session.commit()
    auto_hide_post(post)
    return jsonify({"success": True})

@app.route('/report/comment/<int:comment_id>', methods=['POST'])
@login_required
def report_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    if comment.author.id == current_user.id:
        return jsonify({"error": "You cannot report your own comment!"}), 400
    if is_blocked(current_user, comment.author):
        return jsonify({"error": "You cannot report this user."}), 400
    data = request.get_json()
    reason = data.get('reason', '').strip()
    if not reason:
        return jsonify({"error": "Please provide a reason."}), 400
    existing = Report.query.filter_by(user_id=current_user.id, comment_id=comment.id).first()
    if existing:
        return jsonify({"error": "You already reported this comment."}), 400
    new_report = Report(user_id=current_user.id, comment_id=comment.id, reason=reason)
    db.session.add(new_report)
    db.session.commit()
    auto_hide_comment(comment)
    return jsonify({"success": True})

@app.route('/block/<int:user_id>')
@login_required
def block_user(user_id):
    user_to_block = User.query.get_or_404(user_id)
    if user_to_block.id == current_user.id:
        flash('You cannot block yourself!', 'error')
        return redirect(request.referrer or url_for('home'))
    if user_to_block.is_owner:
        flash('You cannot block the owner!', 'error')
        return redirect(request.referrer or url_for('home'))
    existing = Block.query.filter_by(blocker_id=current_user.id, blocked_id=user_to_block.id).first()
    if existing:
        flash('Already blocked this user.', 'info')
    else:
        new_block = Block(blocker_id=current_user.id, blocked_id=user_to_block.id)
        db.session.add(new_block)
        db.session.commit()
        flash(f'🚫 You have blocked @{user_to_block.username}.', 'success')
    return redirect(request.referrer or url_for('home'))

@app.route('/unblock/<int:user_id>')
@login_required
def unblock_user(user_id):
    user_to_unblock = User.query.get_or_404(user_id)
    block_record = Block.query.filter_by(blocker_id=current_user.id, blocked_id=user_to_unblock.id).first()
    if block_record:
        db.session.delete(block_record)
        db.session.commit()
        flash(f'✅ You unblocked @{user_to_unblock.username}.', 'success')
    else:
        flash('You are not blocking this user.', 'error')
    return redirect(request.referrer or url_for('home'))

@app.route('/admin/reports')
@login_required
def admin_reports():
    if not current_user.is_owner:
        flash('Access denied. Owner only.', 'error')
        return redirect(url_for('home'))
    reports = Report.query.order_by(Report.timestamp.desc()).all()
    html = get_base_head("Admin Panel")
    html += '<div class="p-3"><h5>🛡️ Moderation Dashboard</h5><p class="text-secondary">Posts/comments with 3+ reports are auto-hidden.</p>'
    if not reports:
        html += '<div class="glass-card p-4 text-center text-secondary">No reports yet. Clean community! 🎉</div>'
    else:
        for report in reports:
            status = "Pending"
            status_class = ""
            if report.resolved:
                status = "✅ Resolved (Deleted)"
                status_class = "resolved"
            elif report.dismissed:
                status = "⏭️ Dismissed"
                status_class = "dismissed"
            target = ""
            if report.post_id:
                post = Post.query.get(report.post_id)
                target = f'Post: <a href="/#post-{report.post_id}" target="_blank">{post.content[:50] if post else "Deleted"}...</a>'
                author = post.author.username if post else 'Deleted'
            elif report.comment_id:
                comment = Comment.query.get(report.comment_id)
                target = f'Comment: "{comment.content[:50] if comment else "Deleted"}..."'
                author = comment.author.username if comment else 'Deleted'
            else:
                target = "Orphaned report"
                author = "Unknown"
            reporter = report.user.username if report.user else 'Deleted'
            html += f"""
            <div class="report-item {status_class}">
                <div class="d-flex justify-content-between">
                    <div>
                        <strong>Report #{report.id}</strong> by @{reporter} 
                        <span class="badge bg-secondary">{status}</span>
                    </div>
                    <small class="text-secondary">{report.timestamp.strftime('%b %d, %I:%M %p')}</small>
                </div>
                <div>📌 {target}</div>
                <div class="text-secondary" style="font-size:0.9rem;">Author: @{author}</div>
                <div class="text-secondary" style="font-size:0.9rem;">Reason: "{report.reason}"</div>
                <div class="mt-2">
            """
            if not report.resolved and not report.dismissed:
                html += f"""
                    <form method="POST" action="/admin/resolve/{report.id}" style="display:inline;">
                        <button class="btn btn-danger btn-sm rounded-pill" onclick="return confirm('Delete this content?')">🗑️ Delete & Resolve</button>
                    </form>
                    <form method="POST" action="/admin/dismiss/{report.id}" style="display:inline;">
                        <button class="btn btn-outline-secondary btn-sm rounded-pill">⏭️ Dismiss (Ignore)</button>
                    </form>
                """
            html += """
                </div>
            </div>
            """
    html += '</div>' + get_base_foot()
    return html

@app.route('/admin/resolve/<int:report_id>', methods=['POST'])
@login_required
def admin_resolve(report_id):
    if not current_user.is_owner:
        return jsonify({"error": "Unauthorized"}), 403
    report = Report.query.get_or_404(report_id)
    if report.post_id:
        post = Post.query.get(report.post_id)
        if post:
            db.session.delete(post)
    if report.comment_id:
        comment = Comment.query.get(report.comment_id)
        if comment:
            db.session.delete(comment)
    report.resolved = True
    db.session.commit()
    flash('Content deleted and report resolved.', 'success')
    return redirect(url_for('admin_reports'))

@app.route('/admin/dismiss/<int:report_id>', methods=['POST'])
@login_required
def admin_dismiss(report_id):
    if not current_user.is_owner:
        return jsonify({"error": "Unauthorized"}), 403
    report = Report.query.get_or_404(report_id)
    report.dismissed = True
    report.resolved = False
    db.session.commit()
    flash('Report dismissed. No action taken.', 'info')
    return redirect(url_for('admin_reports'))

# --- Bookmark ---
@app.route('/bookmark/<int:post_id>')
@login_required
def bookmark_post(post_id):
    post = Post.query.get_or_404(post_id)
    is_now = toggle_bookmark(current_user, post)
    return jsonify({"bookmarked": is_now})

# --- Poll vote ---
@app.route('/vote_poll/<int:poll_id>/<int:choice>')
@login_required
def vote_poll(poll_id, choice):
    poll = Poll.query.get_or_404(poll_id)
    post = poll.post
    if post.author.id == current_user.id:
        return jsonify({"error": "You cannot vote on your own poll!"}), 400
    if is_blocked(current_user, post.author):
        return jsonify({"error": "You cannot interact with this user."}), 400
    existing = PollVote.query.filter_by(user_id=current_user.id, poll_id=poll.id).first()
    if existing:
        return jsonify({"error": "You already voted on this poll!"}), 400
    if current_user.get_pulse() < 1 and not current_user.is_owner:
        return jsonify({"error": "You need at least 1 Pulse to vote!"}), 400
    new_vote = PollVote(user_id=current_user.id, poll_id=poll.id, choice=choice)
    db.session.add(new_vote)
    if choice == 1:
        poll.votes1 += 1
    else:
        poll.votes2 += 1
    post.score += 1
    db.session.commit()
    create_notification(post.author.id, current_user.id, 'poll_vote', post_id=post.id)
    return jsonify({
        "success": True,
        "votes1": poll.votes1,
        "votes2": poll.votes2,
        "total": poll.total_votes(),
        "pct1": poll.get_percentage(1),
        "pct2": poll.get_percentage(2)
    })

# --- Home ---
@app.route('/', methods=['GET', 'POST'])
@login_required
def home():
    check_and_expire_trials(current_user)
    delete_expired_stories()
    tab = request.args.get('tab', 'new')
    
    if request.method == 'POST':
        story_file = request.files.get('story_image')
        if story_file and story_file.filename:
            content = request.form.get('content', '')
            if not allowed_file(story_file.filename):
                flash('❌ Invalid file type for story.', 'error')
                return redirect(url_for('home', tab=tab))
            if is_video_file(story_file.filename):
                ext = story_file.filename.rsplit('.', 1)[1].lower()
                filename = f"story_{uuid.uuid4().hex}.{ext}"
                filepath = os.path.join(VIDEO_FOLDER, filename)
                story_file.save(filepath)
                video_url = f"/static/videos/{filename}"
                new_story = Story(user_id=current_user.id, content=content, video_url=video_url)
            else:
                ext = story_file.filename.rsplit('.', 1)[1].lower()
                filename = f"story_{uuid.uuid4().hex}.{ext}"
                filepath = os.path.join(UPLOAD_FOLDER, filename)
                story_file.save(filepath)
                image_url = f"/static/uploads/{filename}"
                new_story = Story(user_id=current_user.id, content=content, image_url=image_url)
            db.session.add(new_story)
            db.session.commit()
            flash('📸 Story uploaded!', 'success')
            return redirect(url_for('home', tab=tab))

        content = request.form.get('content', '').strip()
        if not content:
            flash('Cannot post empty text!', 'error')
            return redirect(url_for('home', tab=tab))

        image_url = None
        video_url = None

        image_file = request.files.get('image')
        if image_file and image_file.filename:
            if not is_premium_user(current_user):
                flash('⭐ You need Premium to upload images!', 'error')
                return redirect(url_for('home', tab=tab))
            if not allowed_file(image_file.filename) or is_video_file(image_file.filename):
                flash('❌ Invalid file type for image.', 'error')
                return redirect(url_for('home', tab=tab))
            ext = image_file.filename.rsplit('.', 1)[1].lower()
            filename = f"{uuid.uuid4().hex}.{ext}"
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            image_file.save(filepath)
            image_url = f"/static/uploads/{filename}"
            flash('📸 Image uploaded!', 'success')

        video_file = request.files.get('video')
        if video_file and video_file.filename:
            if current_user.get_pulse() < 100 and not current_user.is_owner:
                flash('🎥 You need 100 Pulse to upload videos!', 'error')
                return redirect(url_for('home', tab=tab))
            if not allowed_file(video_file.filename) or not is_video_file(video_file.filename):
                flash('❌ Invalid video format.', 'error')
                return redirect(url_for('home', tab=tab))
            ext = video_file.filename.rsplit('.', 1)[1].lower()
            filename = f"{uuid.uuid4().hex}.{ext}"
            filepath = os.path.join(VIDEO_FOLDER, filename)
            video_file.save(filepath)
            video_url = f"/static/videos/{filename}"
            flash('🎥 Video uploaded!', 'success')

        new_post = Post(content=content, author=current_user, image_url=image_url, video_url=video_url)
        db.session.add(new_post)
        db.session.commit()

        poll_option1 = request.form.get('poll_option1', '').strip()
        poll_option2 = request.form.get('poll_option2', '').strip()
        if poll_option1 and poll_option2:
            new_poll = Poll(
                post_id=new_post.id,
                question=content,
                option1=poll_option1,
                option2=poll_option2,
                votes1=0,
                votes2=0
            )
            db.session.add(new_poll)
            db.session.commit()
            flash('📊 Poll added to your post!', 'success')

        tag_names = extract_hashtags(content)
        for tag_name in tag_names:
            tag_name = tag_name.lower()
            hashtag = Hashtag.query.filter_by(name=tag_name).first()
            if not hashtag:
                hashtag = Hashtag(name=tag_name)
                db.session.add(hashtag)
                db.session.commit()
            post_tag = PostHashtag(post_id=new_post.id, hashtag_id=hashtag.id)
            db.session.add(post_tag)
        db.session.commit()
        flash('Post published! 🚀', 'success')
        return redirect(url_for('home', tab=tab))

    # --- GET ---
    all_stories = Story.query.order_by(Story.timestamp.desc()).all()
    blocked_ids = get_blocked_ids(current_user)
    
    if tab == 'new':
        followed_ids = [f.followed_id for f in Follow.query.filter_by(follower_id=current_user.id).all()]
        if followed_ids:
            all_posts = Post.query.filter(
                Post.user_id.in_(followed_ids),
                Post.hidden == False
            ).order_by(Post.timestamp.desc()).all()
        else:
            all_posts = []
    elif tab == 'trending':
        all_hashtags = Hashtag.query.all()
        sorted_hashtags = sorted(all_hashtags, key=lambda h: h.get_score(), reverse=True)
        trending_tags = [h.name for h in sorted_hashtags[:5]]
        trending_posts = []
        if trending_tags:
            tag_objs = Hashtag.query.filter(Hashtag.name.in_(trending_tags)).all()
            post_ids = set()
            for tag in tag_objs:
                for ph in tag.posts:
                    if not ph.post.hidden:
                        post_ids.add(ph.post_id)
            trending_posts = Post.query.filter(Post.id.in_(post_ids)).order_by(Post.timestamp.desc()).all()
        all_posts = trending_posts
    elif tab == 'for_you':
        all_posts = Post.query.filter(Post.hidden == False).all()
        now = datetime.utcnow()
        for post in all_posts:
            hours_ago = (now - post.timestamp).total_seconds() / 3600
            post.hot_score = post.score / (hours_ago + 2)
        all_posts.sort(key=lambda p: p.hot_score, reverse=True)
    else:
        all_posts = Post.query.filter(Post.hidden == False).order_by(Post.timestamp.desc()).all()

    if blocked_ids:
        all_posts = [p for p in all_posts if p.user_id not in blocked_ids]

    html = get_base_head("Home")
    for message, category in get_flashed_messages(with_categories=True):
        html += f'<div class="flash-message" data-message="{message}" data-category="{category}"></div>'
    
    if current_user.is_founding_member():
        days_left = (current_user.premium_expiry - datetime.utcnow()).days
        html += f"""
        <div class="founding-banner">
            <span>⭐</span>
            <span>You're a Founding Member! 🎉 <strong>{days_left}</strong> days of free Premium left.</span>
        </div>
        """
    elif current_user.is_premium:
        html += """
        <div class="founding-banner" style="background:var(--glass-bg);border-color:var(--accent);color:var(--text-primary);">
            <span>👑</span>
            <span>You're a Premium Member! Thanks for supporting Nexus Pulse. ❤️</span>
        </div>
        """

    pulse = current_user.get_pulse()
    pulse_level = current_user.get_pulse_level()
    can_post_video = pulse >= 100 or current_user.is_owner
    user_has_premium = is_premium_user(current_user)
    avatar = get_avatar_url(current_user)
    
    html += f"""
    <div class="composer-wrapper">
        <form method="POST" enctype="multipart/form-data" id="postForm">
            <div class="d-flex gap-2 align-items-center">
                <img src="{avatar}" width="40" height="40" class="post-avatar">
                <input type="text" class="form-control composer-input" name="content" placeholder="What's happening? Use #tags!" required id="postContent">
                <button class="btn btn-primary rounded-pill px-4 fw-bold" type="submit">Post</button>
            </div>
            <div class="d-flex align-items-center gap-2 mt-2 ps-2 flex-wrap">
    """
    if user_has_premium:
        html += """
                <button class="btn btn-outline-secondary btn-sm rounded-pill" type="button" onclick="document.getElementById('imageUpload').click();">
                    <i class="bi bi-image"></i> Media
                </button>
                <input type="file" name="image" id="imageUpload" accept="image/*" style="display:none;">
        """
    else:
        html += '<small class="text-secondary">⭐ <a href="/premium" class="text-decoration-none" style="color:var(--accent);">Upgrade</a> for images.</small>'
    if can_post_video:
        html += """
                <button class="btn btn-outline-secondary btn-sm rounded-pill" type="button" onclick="document.getElementById('videoUpload').click();">
                    <i class="bi bi-film"></i> Video
                </button>
                <input type="file" name="video" id="videoUpload" accept="video/*" style="display:none;">
                <small class="text-secondary">Max 20MB</small>
        """
    else:
        needed = 100 - pulse
        html += f'<small class="text-secondary">🎥 <strong>{needed}</strong> more Pulse for videos.</small>'
    
    html += """
                <button type="button" class="poll-composer-toggle" id="pollToggle" onclick="togglePollInputs()">
                    <i class="bi bi-bar-chart"></i> Poll
                </button>
            </div>
            <div class="poll-inputs" id="pollInputs">
                <input type="text" name="poll_option1" placeholder="Option 1" class="form-control form-control-sm">
                <input type="text" name="poll_option2" placeholder="Option 2" class="form-control form-control-sm">
                <small class="text-secondary" style="font-size:0.7rem;width:100%;">Voters pay 1 Pulse · Creator earns 1 Pulse per vote</small>
            </div>
    """
    html += f"""
            <div class="mt-2 text-secondary" style="font-size:0.8rem;">
                <i class="bi bi-heart-pulse"></i> Pulse: <strong class="text-light">{pulse}</strong> · Level: <span class="pulse-level">{pulse_level}</span>
                <button class="btn btn-outline-secondary btn-sm rounded-pill ms-2" type="button" onclick="document.getElementById('storyUpload').click();" style="font-size:0.7rem;">
                    <i class="bi bi-plus-circle"></i> Add Story
                </button>
                <input type="file" name="story_image" id="storyUpload" accept="image/*,video/*" style="display:none;">
            </div>
        </form>
    </div>
    <script>
    function togglePollInputs() {{
        const inputs = document.getElementById('pollInputs');
        const btn = document.getElementById('pollToggle');
        inputs.classList.toggle('show');
        btn.classList.toggle('active');
        if (inputs.classList.contains('show')) {{
            btn.innerHTML = '<i class="bi bi-x-circle"></i> Remove Poll';
        }} else {{
            btn.innerHTML = '<i class="bi bi-bar-chart"></i> Poll';
        }}
    }}
    </script>
    """

    if all_stories:
        html += '<div class="story-row">'
        for story in all_stories:
            if story.author.id in blocked_ids:
                continue
            story_avatar = get_avatar_url(story.author)
            has_viewed = StoryView.query.filter_by(user_id=current_user.id, story_id=story.id).first() is not None
            border_color = "var(--accent)" if not has_viewed else "var(--glass-border)"
            html += f"""
            <div style="text-align: center; cursor: pointer;" onclick="window.location.href='/story/{story.id}'">
                <div class="story-avatar" style="border-color: {border_color};">
                    <img src="{story_avatar}" alt="{story.author.username}">
                </div>
                <span class="story-username">{story.author.username}</span>
            </div>
            """
        html += '</div>'

    html += f"""
    <div class="d-flex gap-1 px-3 py-2" style="background:var(--glass-bg);backdrop-filter:blur(8px);border-radius:var(--radius);border:1px solid var(--glass-border);margin-bottom:12px;">
        <a href="/?tab=new" class="btn btn-sm rounded-pill px-3 {'btn-primary' if tab == 'new' else 'btn-outline-secondary'}">Following</a>
        <a href="/?tab=for_you" class="btn btn-sm rounded-pill px-3 {'btn-primary' if tab == 'for_you' else 'btn-outline-secondary'}">For You</a>
        <a href="/?tab=trending" class="btn btn-sm rounded-pill px-3 {'btn-primary' if tab == 'trending' else 'btn-outline-secondary'}">Trending</a>
    </div>
    """

    if tab == 'trending':
        html += """
        <div class="glass-card p-3" style="margin-bottom:12px;">
            <h6 class="mb-2">🔥 Trending Hashtags</h6>
        """
        all_tags = Hashtag.query.all()
        sorted_tags = sorted(all_tags, key=lambda h: h.get_score(), reverse=True)
        if sorted_tags:
            for idx, tag in enumerate(sorted_tags[:8], 1):
                html += f"""
                <div class="d-flex justify-content-between py-1">
                    <span><span class="text-secondary me-2">#{idx}</span><a href="/hashtag/{tag.name}" class="text-decoration-none" style="color:var(--text-primary);">{tag.name}</a></span>
                    <span class="text-secondary">{tag.get_score()} posts</span>
                </div>
                """
        else:
            html += '<p class="text-secondary small">No hashtags yet.</p>'
        html += "</div>"
        
    if tab == 'new' and not all_posts:
        html += '<div class="glass-card p-4 text-center text-secondary"><i class="bi bi-people" style="font-size:3rem;display:block;margin-bottom:12px;"></i><p>You aren\'t following anyone yet!<br>Visit a profile and click <strong>Follow</strong> to see their posts here.</p></div>'

    if all_posts:
        for post in all_posts:
            user_vote = get_user_vote(post.id)
            avatar_url = get_avatar_url(post.author)
            badge = render_badge(post.author)
            up_class = "vote-up-active" if user_vote == 1 else "text-secondary"
            down_class = "vote-down-active" if user_vote == -1 else "text-secondary"
            is_author = (post.author.id == current_user.id)
            hot_badge = '<span class="badge bg-danger ms-1" style="font-size:0.6rem;">🔥 Hot</span>' if tab == 'for_you' and post.score > 5 else ''
            linked_content = linkify_hashtags(post.content)
            tag_badges = ""
            for ph in post.hashtags:
                tag_badges += f'<a href="/hashtag/{ph.hashtag.name}" class="hashtag-link">#{ph.hashtag.name}</a>'

            bookmarked = is_bookmarked(current_user, post)
            bookmark_icon = 'bi-bookmark-fill' if bookmarked else 'bi-bookmark'
            bookmark_color = 'var(--accent)' if bookmarked else 'var(--text-secondary)'

            report_btn = f'<span class="action-btn" onclick="reportPost({post.id})" title="Report"><i class="bi bi-flag"></i></span>'

            html += f"""
            <div class="feed-post" id="post-{post.id}">
                <div class="d-flex gap-2">
                    <a href="/profile/{post.author.id}" style="text-decoration:none;">
                        <img src="{avatar_url}" class="post-avatar">
                    </a>
                    <div class="flex-grow-1">
                        <div class="d-flex justify-content-between align-items-center">
                            <div>
                                <a href="/profile/{post.author.id}" class="text-decoration-none" style="color:inherit;">
                                    <span class="post-username">{badge}{post.author.username}</span>
                                </a>
                                <span class="post-timestamp"> · {post.timestamp.strftime('%b %d')}</span>
                                {hot_badge}
                                {f'<span class="badge bg-warning text-dark ms-1" style="font-size:0.6rem;">🎥</span>' if post.video_url else ''}
                                {f'<span class="badge bg-info ms-1" style="font-size:0.6rem;">📊</span>' if post.poll else ''}
                                {f'<span class="badge bg-danger ms-1" style="font-size:0.6rem;">🚫 Hidden</span>' if post.hidden else ''}
                            </div>
                            <div>
                                {"<a href='#' class='text-secondary me-1' onclick='editPost("+str(post.id)+")' style='font-size:0.9rem;'><i class='bi bi-pencil'></i></a>" if is_author else ""}
                                {"<a href='#' class='text-danger' onclick='deletePost("+str(post.id)+")' style='font-size:0.9rem;'><i class='bi bi-trash'></i></a>" if is_author else ""}
                            </div>
                        </div>
                        <div class="post-content" id="post-text-{post.id}">{linked_content}</div>
                        {f'<img src="{post.image_url}" class="img-fluid-post">' if post.image_url else ''}
                        {f'<video src="{post.video_url}" class="video-fluid-post" controls playsinline></video>' if post.video_url else ''}
                        <div>{tag_badges}</div>
            """

            if post.poll:
                poll = post.poll
                user_poll_vote = PollVote.query.filter_by(user_id=current_user.id, poll_id=poll.id).first()
                voted = user_poll_vote is not None
                choice = user_poll_vote.choice if voted else None
                total = poll.total_votes()
                pct1 = poll.get_percentage(1)
                pct2 = poll.get_percentage(2)
                can_vote = not is_author and not voted and current_user.get_pulse() >= 1 and not is_blocked(current_user, post.author)
                
                html += f"""
                <div class="poll-container" id="poll-{poll.id}">
                    <div style="font-size:0.8rem; color:var(--text-secondary); margin-bottom:6px;">
                        <i class="bi bi-bar-chart"></i> Poll · {total} vote{'s' if total != 1 else ''}
                        {f' · You voted' if voted else ''}
                        {f' · Creator cannot vote' if is_author else ''}
                    </div>
                    <div class="poll-option {('voted' if voted and choice == 1 else '')}" id="poll-opt1-{poll.id}" onclick="votePoll({poll.id}, 1)">
                        <div class="bar {'winner' if pct1 >= pct2 and total > 0 else ''}" style="width:{pct1}%;"></div>
                        <div class="label">
                            <span>{poll.option1}</span>
                            <span>{pct1}% ({poll.votes1})</span>
                        </div>
                    </div>
                    <div class="poll-option {('voted' if voted and choice == 2 else '')}" id="poll-opt2-{poll.id}" onclick="votePoll({poll.id}, 2)">
                        <div class="bar {'winner' if pct2 > pct1 and total > 0 else ''}" style="width:{pct2}%;"></div>
                        <div class="label">
                            <span>{poll.option2}</span>
                            <span>{pct2}% ({poll.votes2})</span>
                        </div>
                    </div>
                    <div style="font-size:0.7rem; color:var(--text-secondary); margin-top:4px;">
                        ⚡ Costs 1 Pulse to vote · Creator earns 1 Pulse per vote
                        {(' · ✅ You voted!' if voted else '')}
                        {(' · ❌ You need 1+ Pulse to vote' if not is_author and not voted and current_user.get_pulse() < 1 and not current_user.is_owner else '')}
                    </div>
                </div>
                <script>
                function votePoll(pollId, choice) {{
                    fetch('/vote_poll/' + pollId + '/' + choice)
                        .then(res => res.json())
                        .then(data => {{
                            if (data.success) {{
                                document.getElementById('poll-opt1-' + pollId).querySelector('.bar').style.width = data.pct1 + '%';
                                document.getElementById('poll-opt2-' + pollId).querySelector('.bar').style.width = data.pct2 + '%';
                                document.getElementById('poll-opt1-' + pollId).querySelector('.label span:last-child').textContent = data.pct1 + '% (' + data.votes1 + ')';
                                document.getElementById('poll-opt2-' + pollId).querySelector('.label span:last-child').textContent = data.pct2 + '% (' + data.votes2 + ')';
                                document.getElementById('poll-' + pollId).querySelector('div:first-child').innerHTML = '<i class="bi bi-bar-chart"></i> Poll · ' + data.total + ' vote' + (data.total != 1 ? 's' : '') + ' · You voted';
                                document.getElementById('poll-opt1-' + pollId).classList.add('voted');
                                document.getElementById('poll-opt2-' + pollId).classList.add('voted');
                                document.getElementById('poll-opt1-' + pollId).onclick = null;
                                document.getElementById('poll-opt2-' + pollId).onclick = null;
                                showToast('✅ Vote cast! Creator earned 1 Pulse.', 'success');
                            }} else {{
                                showToast(data.error || 'Error voting.', 'error');
                            }}
                        }})
                        .catch(() => showToast('Error voting.', 'error'));
                }}
                </script>
                """

            html += f"""
                        <div class="post-actions">
                            <span class="action-btn vote-btn" data-postid="{post.id}" data-direction="up">
                                <i class="bi bi-arrow-up icon {up_class}"></i>
                            </span>
                            <span class="fw-bold" id="score-{post.id}" style="min-width:24px;text-align:center;color:#fff;">{post.score}</span>
                            <span class="action-btn vote-btn" data-postid="{post.id}" data-direction="down">
                                <i class="bi bi-arrow-down icon {down_class}"></i>
                            </span>
                            <span class="action-btn" data-bs-toggle="collapse" href="#comments-{post.id}" role="button" aria-expanded="false">
                                <i class="bi bi-chat icon"></i>
                                <span class="count">{len(post.comments)}</span>
                            </span>
                            <span class="action-btn" onclick="toggleBookmark({post.id})" id="bookmark-{post.id}">
                                <i class="bi {bookmark_icon}" style="color:{bookmark_color};"></i>
                            </span>
                            {report_btn}
                        </div>
                        <div class="collapse mt-2" id="comments-{post.id}">
                            <div class="pt-2" style="border-top:1px solid var(--glass-border);">
            """
            for comment in post.comments:
                if comment.hidden or comment.author.id in blocked_ids:
                    continue
                c_avatar = get_avatar_url(comment.author, 24)
                c_badge = render_badge(comment.author)
                is_comment_author = (comment.author.id == current_user.id)
                report_comment_btn = f'<a href="#" class="text-secondary ms-1" onclick="reportComment({comment.id})" style="font-size:0.7rem;"><i class="bi bi-flag"></i></a>'
                html += f"""
                            <div class="comment-item" id="comment-{comment.id}">
                                <img src="{c_avatar}" class="comment-avatar">
                                <div class="comment-body">
                                    <div>
                                        <span class="comment-username">{c_badge}{comment.author.username}</span>
                                        <span class="comment-time">{comment.timestamp.strftime('%I:%M %p')}</span>
                                        {"<a href='#' class='text-danger ms-1' onclick='deleteComment("+str(comment.id)+")' style='font-size:0.7rem;'><i class='bi bi-trash'></i></a>" if is_comment_author else ""}
                                        {report_comment_btn}
                                    </div>
                                    <p class="comment-text" id="comment-text-{comment.id}">{comment.content}</p>
                                </div>
                            </div>
                """
            if not post.comments or all(c.hidden or c.author.id in blocked_ids for c in post.comments):
                html += '<p class="text-secondary small mb-2">No comments yet.</p>'
            html += f"""
                            <form method="POST" action="/comment/{post.id}" class="mt-1 d-flex gap-1">
                                <input type="text" class="form-control form-control-sm" name="comment" placeholder="Write a reply..." required style="background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;border-radius:30px;padding:4px 12px;">
                                <button class="btn btn-primary btn-sm" type="submit">Reply</button>
                            </form>
                        </div>
                    </div>
                </div>
            </div>
            """
    else:
        if tab != 'new':
            html += '<div class="glass-card p-4 text-center text-secondary"><i class="bi bi-inbox" style="font-size:3rem;display:block;margin-bottom:12px;"></i><p>No posts yet. Be the first!</p></div>'

    html += """
    <script>
    document.addEventListener('DOMContentLoaded', function() {
        var storyInput = document.getElementById('storyUpload');
        if (storyInput) {
            storyInput.addEventListener('change', function() {
                if (this.files.length > 0) {
                    this.closest('form').submit();
                }
            });
        }
        document.querySelectorAll('.vote-btn').forEach(btn => {
            btn.addEventListener('click', function(e) {
                e.preventDefault();
                const postId = this.dataset.postid;
                const direction = this.dataset.direction;
                const url = '/vote/' + postId + '/' + direction;
                const scoreSpan = document.getElementById('score-' + postId);
                const upBtn = this.parentElement.querySelector('.vote-btn[data-direction="up"] i');
                const downBtn = this.parentElement.querySelector('.vote-btn[data-direction="down"] i');
                this.style.opacity = '0.5';
                fetch(url)
                    .then(res => res.json())
                    .then(data => {
                        if (data.success) {
                            scoreSpan.textContent = data.score;
                            if (data.user_vote === 1) {
                                upBtn.className = 'bi bi-arrow-up icon vote-up-active';
                                downBtn.className = 'bi bi-arrow-down icon text-secondary';
                            } else if (data.user_vote === -1) {
                                upBtn.className = 'bi bi-arrow-up icon text-secondary';
                                downBtn.className = 'bi bi-arrow-down icon vote-down-active';
                            } else {
                                upBtn.className = 'bi bi-arrow-up icon text-secondary';
                                downBtn.className = 'bi bi-arrow-down icon text-secondary';
                            }
                            this.style.opacity = '1';
                        } else {
                            this.style.opacity = '1';
                            showToast(data.error || 'Error voting.', 'error');
                        }
                    }).catch(() => {
                        this.style.opacity = '1';
                        showToast('Network error. Please try again.', 'error');
                    });
            });
        });
    });
    function editPost(id) { 
        const text = document.getElementById('post-text-' + id);
        const current = text.textContent;
        const input = prompt('Edit your post:', current);
        if (input && input.trim()) {
            fetch('/edit_post/'+id, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({content:input.trim()})})
            .then(r=>r.json()).then(d=>{ if(d.success){ text.textContent = input.trim(); showToast('Updated!','success'); } });
        }
    }
    function deletePost(id) {
        if(!confirm('Delete this post?')) return;
        fetch('/delete_post/'+id, {method:'POST'}).then(r=>r.json()).then(d=>{ if(d.success){ document.getElementById('post-'+id).remove(); showToast('Deleted.','info'); } });
    }
    function deleteComment(id) {
        if(!confirm('Delete comment?')) return;
        fetch('/delete_comment/'+id, {method:'POST'}).then(r=>r.json()).then(d=>{ if(d.success){ document.getElementById('comment-'+id).remove(); showToast('Deleted.','info'); } });
    }
    </script>
    """
    html += get_base_foot()
    return html

# --- Notifications ---
@app.route('/notifications')
@login_required
def notifications():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    blocked_ids = get_blocked_ids(current_user)
    query = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.timestamp.desc())
    if blocked_ids:
        query = query.filter(~Notification.actor_id.in_(blocked_ids))
    notifs = query.all()
    
    html = get_base_head("Notifications")
    html += '<div class="p-2"><h5 class="mb-3">🔔 Notifications</h5>'
    if not notifs:
        html += '<div class="glass-card p-4 text-center text-secondary"><i class="bi bi-bell-slash" style="font-size:3rem;display:block;margin-bottom:12px;"></i><p>No notifications yet.</p></div>'
    else:
        for n in notifs:
            actor_avatar = get_avatar_url(n.actor, 24)
            is_unread_class = 'unread' if not n.is_read else ''
            text = ""
            if n.type == 'follow':
                text = f'<strong>{n.actor.username}</strong> started following you.'
            elif n.type == 'like':
                text = f'<strong>{n.actor.username}</strong> liked your <a href="/#post-{n.post_id}" style="color:var(--accent);">post</a>.'
            elif n.type == 'comment':
                text = f'<strong>{n.actor.username}</strong> commented on your <a href="/#post-{n.post_id}" style="color:var(--accent);">post</a>: "{n.comment.content[:50]}"'
            elif n.type == 'poll_vote':
                text = f'<strong>{n.actor.username}</strong> voted on your <a href="/#post-{n.post_id}" style="color:var(--accent);">poll</a>! (+1 Pulse)'
            html += f"""
            <div class="notification-item {is_unread_class}">
                <div class="d-flex gap-2 align-items-center">
                    <img src="{actor_avatar}" class="post-avatar" style="width:24px;height:24px;">
                    <div style="flex:1;">{text}</div>
                    <small class="text-secondary">{n.timestamp.strftime('%b %d, %I:%M %p')}</small>
                </div>
            </div>
            """
    html += '</div>' + get_base_foot()
    return html

@app.route('/unread_notifications')
@login_required
def unread_notifications():
    blocked_ids = get_blocked_ids(current_user)
    query = Notification.query.filter_by(user_id=current_user.id, is_read=False)
    if blocked_ids:
        query = query.filter(~Notification.actor_id.in_(blocked_ids))
    count = query.count()
    return jsonify({"count": count})

# --- Follow / Unfollow ---
@app.route('/follow/<int:user_id>')
@login_required
def follow_user(user_id):
    user_to_follow = User.query.get_or_404(user_id)
    if user_to_follow.id == current_user.id:
        flash('You cannot follow yourself!', 'error')
        return redirect(request.referrer or url_for('home'))
    if is_blocked(current_user, user_to_follow):
        flash('You cannot follow this user.', 'error')
        return redirect(request.referrer or url_for('home'))
    existing = Follow.query.filter_by(follower_id=current_user.id, followed_id=user_to_follow.id).first()
    if existing:
        flash('Already following this user.', 'info')
    else:
        new_follow = Follow(follower_id=current_user.id, followed_id=user_to_follow.id)
        db.session.add(new_follow)
        db.session.commit()
        create_notification(user_to_follow.id, current_user.id, 'follow')
        flash(f'You are now following @{user_to_follow.username}!', 'success')
    return redirect(request.referrer or url_for('home'))

@app.route('/unfollow/<int:user_id>')
@login_required
def unfollow_user(user_id):
    user_to_unfollow = User.query.get_or_404(user_id)
    follow_record = Follow.query.filter_by(follower_id=current_user.id, followed_id=user_to_unfollow.id).first()
    if follow_record:
        db.session.delete(follow_record)
        db.session.commit()
        flash(f'You unfollowed @{user_to_unfollow.username}.', 'info')
    else:
        flash('You are not following this user.', 'error')
    return redirect(request.referrer or url_for('home'))

# --- Story ---
@app.route('/story/<int:story_id>')
@login_required
def view_story(story_id):
    story = Story.query.get_or_404(story_id)
    if is_blocked(current_user, story.author):
        flash('You cannot view this story.', 'error')
        return redirect(url_for('home'))
    if story.user_id != current_user.id:
        existing_view = StoryView.query.filter_by(user_id=current_user.id, story_id=story_id).first()
        if not existing_view:
            new_view = StoryView(user_id=current_user.id, story_id=story_id)
            db.session.add(new_view)
            db.session.commit()
    author = User.query.get(story.user_id)
    avatar_url = get_avatar_url(author)
    hours_left = max(0, 24 - (datetime.utcnow() - story.timestamp).total_seconds() / 3600)
    html = get_base_head(f"{author.username}'s Story")
    html += f"""
    <div style="background: #000; min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 20px;">
        <div style="max-width: 400px; width: 100%;">
            <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 16px;">
                <img src="{avatar_url}" width="40" height="40" style="border-radius: 50%; border: 2px solid var(--accent);">
                <div>
                    <strong style="color: white;">{author.username}</strong>
                    <div style="color: #888; font-size: 0.8rem;">{story.timestamp.strftime('%I:%M %p')} · {story.get_view_count()} views</div>
                </div>
                <a href="/" style="margin-left: auto; color: white; text-decoration: none; font-size: 1.5rem;">✕</a>
            </div>
            <div style="background: #1a1a2e; border-radius: 16px; padding: 20px; min-height: 300px; display: flex; flex-direction: column; align-items: center; justify-content: center;">
                {f'<p style="color: white; font-size: 1.2rem; text-align: center;">{story.content}</p>' if story.content else ''}
                {f'<img src="{story.image_url}" style="max-width: 100%; max-height: 500px; border-radius: 12px;">' if story.image_url else ''}
                {f'<video src="{story.video_url}" style="max-width: 100%; max-height: 500px; border-radius: 12px;" controls autoplay></video>' if story.video_url else ''}
            </div>
            <div style="margin-top: 16px; display: flex; justify-content: space-between; color: #888; font-size: 0.8rem;">
                <span>💬 {story.get_view_count()} views</span>
                <span>⏰ {int(hours_left)}h left</span>
            </div>
            <div style="margin-top: 20px; text-align: center;">
                <a href="/" style="color: var(--accent); text-decoration: none; font-weight: 600;">← Back to Feed</a>
            </div>
        </div>
    </div>
    """
    html += get_base_foot()
    return html

# --- Hashtag ---
@app.route('/hashtag/<tag_name>')
@login_required
def hashtag_page(tag_name):
    tag = Hashtag.query.filter_by(name=tag_name.lower()).first_or_404()
    posts = [ph.post for ph in tag.posts if not ph.post.hidden]
    posts.sort(key=lambda p: p.timestamp, reverse=True)
    blocked_ids = get_blocked_ids(current_user)
    posts = [p for p in posts if p.user_id not in blocked_ids]
    
    html = get_base_head(f"#{tag_name}")
    html += f"""
    <div class="glass-card p-3" style="margin-bottom:12px;">
        <div class="d-flex align-items-center gap-3">
            <a href="/" class="text-decoration-none text-secondary"><i class="bi bi-arrow-left fs-5"></i></a>
            <div>
                <h5 class="mb-0">#{tag_name}</h5>
                <span class="text-secondary" style="font-size:0.8rem;">{len(posts)} posts</span>
            </div>
        </div>
    </div>
    """
    if posts:
        for post in posts:
            avatar_url = get_avatar_url(post.author)
            badge = render_badge(post.author)
            linked_content = linkify_hashtags(post.content)
            html += f"""
            <div class="feed-post">
                <div class="d-flex gap-2">
                    <img src="{avatar_url}" class="post-avatar">
                    <div>
                        <span class="post-username">{badge}{post.author.username}</span>
                        <span class="post-timestamp"> · {post.timestamp.strftime('%b %d')}</span>
                        <div class="post-content">{linked_content}</div>
                        {f'<img src="{post.image_url}" class="img-fluid-post">' if post.image_url else ''}
                        {f'<video src="{post.video_url}" class="video-fluid-post" controls playsinline></video>' if post.video_url else ''}
                    </div>
                </div>
            </div>
            """
    else:
        html += '<div class="glass-card p-4 text-center text-secondary">No posts with #{tag_name} yet.</div>'
    html += get_base_foot()
    return html

# --- Premium ---
@app.route('/premium', methods=['GET', 'POST'])
@login_required
def premium():
    if request.method == 'POST':
        action = request.form.get('action')
        method = request.form.get('method')
        if action == 'buy':
            if current_user.is_premium: flash('Already Premium!', 'info'); return redirect(url_for('premium'))
            if method == 'card': flash('💳 Payment simulated via Card!', 'success')
            elif method == 'paypal': flash('🟦 Payment simulated via PayPal!', 'success')
            else: flash('Payment error.', 'error'); return redirect(url_for('premium'))
            current_user.is_premium = True; current_user.premium_since = datetime.utcnow(); db.session.commit()
            flash('💎 Premium unlocked!', 'success'); return redirect(url_for('premium'))
        elif action == 'pulse_unlock':
            if current_user.is_premium: flash('Already Premium!', 'info'); return redirect(url_for('premium'))
            if current_user.has_used_pulse_unlock: flash('Already used Pulse unlock!', 'info'); return redirect(url_for('premium'))
            if current_user.get_pulse() >= 2000:
                current_user.is_premium = True; current_user.premium_since = datetime.utcnow(); current_user.has_used_pulse_unlock = True
                db.session.commit(); flash('🏆 Unlocked with Pulse!', 'success')
            else: flash(f'Need {2000 - current_user.get_pulse()} more Pulse.', 'error')
            return redirect(url_for('premium'))
    html = get_base_head("Premium")
    for message, category in get_flashed_messages(with_categories=True): html += f'<div class="flash-message" data-message="{message}" data-category="{category}"></div>'
    if current_user.is_founding_member():
        days_left = (current_user.premium_expiry - datetime.utcnow()).days
        html += f"""
        <div class="glass-card p-4 text-center"><div style="font-size:4rem;">⭐</div><h1 style="color:var(--gold);">Founding Member</h1><p class="text-secondary">You have <strong>{days_left} days</strong> of free Premium remaining.</p><a href="/" class="btn btn-primary rounded-pill px-5">Go to Feed</a></div>
        """
    elif current_user.is_premium:
        since = current_user.premium_since.strftime('%B %d, %Y') if current_user.premium_since else 'recently'
        html += f"""
        <div class="glass-card p-4 text-center"><div style="font-size:4rem;">👑</div><h1 style="color:var(--gold);">Premium Member</h1><p class="text-secondary">Since {since}</p><a href="/" class="btn btn-primary rounded-pill px-5">Go to Feed</a></div>
        """
    else:
        pulse = current_user.get_pulse(); progress = min(100, (pulse / 2000) * 100); can_unlock = pulse >= 2000 and not current_user.has_used_pulse_unlock
        html += f"""
        <div class="p-3">
            <div class="glass-card p-4 text-center mb-3">
                <div style="font-size:3rem;">💳</div>
                <h4>Lazy Mode</h4>
                <p class="lead">R20 / $2</p>
                <button class="btn btn-gold rounded-pill px-5" data-bs-toggle="modal" data-bs-target="#checkoutModal">Buy Premium</button>
            </div>
            <div class="glass-card p-4 text-center">
                <div style="font-size:3rem;">🏆</div>
                <h4>Grind Mode</h4>
                <p class="mb-1">Pulse: <strong>{pulse}</strong> / 2000</p>
                <div class="progress" style="height:8px;width:100%;background:var(--glass-border);">
                    <div class="progress-bar" style="width:{progress}%;background:var(--gold);"></div>
                </div>
                <div class="mt-3">
        """
        if can_unlock:
            html += '<form method="POST"><input type="hidden" name="action" value="pulse_unlock"><button class="btn btn-success rounded-pill px-5" type="submit">🚀 Unlock for Free</button></form>'
        elif current_user.has_used_pulse_unlock:
            html += '<p class="text-secondary">Already used.</p>'
        else:
            html += f'<p class="text-secondary">Need {2000 - pulse} more Pulse.</p>'
        html += """
                </div>
            </div>
        </div>
        <div class="modal fade" id="checkoutModal" tabindex="-1"><div class="modal-dialog modal-dialog-centered"><div class="modal-content" style="background:var(--bg-secondary);color:var(--text-primary);border:1px solid var(--glass-border);"><div class="modal-header border-bottom"><h5>💎 Checkout</h5><button type="button" class="btn-close" data-bs-dismiss="modal"></button></div><div class="modal-body"><div class="d-flex gap-2 mb-3"><div class="p-3 border rounded flex-fill text-center active" id="cardMethod" onclick="selectMethod('card')" style="border-color:var(--accent);background:rgba(139,92,246,0.1);">💳 Card</div><div class="p-3 border rounded flex-fill text-center" id="paypalMethod" onclick="selectMethod('paypal')" style="border-color:var(--glass-border);">🟦 PayPal</div></div><form method="POST" action="/premium"><input type="hidden" name="action" value="buy"><input type="hidden" name="method" id="selectedMethod" value="card"><div id="cardFields"><div class="mb-2"><input class="form-control" placeholder="Card Number" value="4242 4242 4242 4242" style="background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;"></div><div class="row g-2"><div class="col-6"><input class="form-control" placeholder="MM/YY" value="12/28" style="background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;"></div><div class="col-6"><input class="form-control" placeholder="CVC" value="123" style="background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;"></div></div></div><div id="paypalFields" style="display:none;" class="text-center py-3"><h5>🟦 PayPal</h5><p class="text-secondary">Simulated.</p></div><button class="btn btn-gold w-100 mt-3 rounded-pill" type="submit">Pay Now</button></form></div></div></div></div>
        <script>function selectMethod(m){document.getElementById('selectedMethod').value=m;document.getElementById('cardMethod').className='p-3 border rounded flex-fill text-center'+(m==='card'?' active':'');document.getElementById('paypalMethod').className='p-3 border rounded flex-fill text-center'+(m==='paypal'?' active':'');document.getElementById('cardFields').style.display=m==='card'?'block':'none';document.getElementById('paypalFields').style.display=m==='paypal'?'block':'none';}</script>
        """
    html += get_base_foot()
    return html

# --- Profile ---
@app.route('/profile', defaults={'user_id': None}, methods=['GET', 'POST'])
@app.route('/profile/<int:user_id>', methods=['GET', 'POST'])
@login_required
def profile(user_id):
    if user_id is None:
        user = current_user
    else:
        user = User.query.get_or_404(user_id)
        if is_blocked(current_user, user):
            flash('You cannot view this profile.', 'error')
            return redirect(url_for('home'))
    
    if request.method == 'POST' and user_id is None:
        if 'avatar_file' in request.files:
            file = request.files['avatar_file']
            if file and file.filename:
                if not allowed_file(file.filename) or is_video_file(file.filename):
                    flash('❌ Invalid file type.', 'error'); return redirect(url_for('profile'))
                try:
                    ext = file.filename.rsplit('.', 1)[1].lower()
                    filename = f"avatar_{current_user.id}_{uuid.uuid4().hex}.{ext}"
                    filepath = os.path.join(AVATAR_FOLDER, filename)
                    file.save(filepath)
                    old_pic = current_user.profile_pic
                    if old_pic and old_pic.startswith('/static/avatars/'):
                        old_path = old_pic.lstrip('/')
                        if os.path.exists(old_path): os.remove(old_path)
                    current_user.profile_pic = f"/static/avatars/{filename}"
                    db.session.commit()
                    flash('Profile picture updated!', 'success')
                    return redirect(url_for('profile'))
                except Exception as e:
                    flash(f'⚠️ Upload failed: {str(e)}', 'error')
                    return redirect(url_for('profile'))
            else: flash('No file selected.', 'error'); return redirect(url_for('profile'))
        else:
            new_pic = request.form.get('profile_pic')
            if new_pic and new_pic.strip():
                old_pic = current_user.profile_pic
                if old_pic and old_pic.startswith('/static/avatars/'):
                    old_path = old_pic.lstrip('/')
                    if os.path.exists(old_path): os.remove(old_path)
                current_user.profile_pic = new_pic.strip()
                db.session.commit()
                flash('Profile picture updated!', 'success')
            return redirect(url_for('profile'))

    user_posts = Post.query.filter_by(user_id=user.id, hidden=False).order_by(Post.timestamp.desc()).all()
    avatar_url = get_avatar_url(user, 90)
    badge = render_badge(user)
    
    follower_count = Follow.query.filter_by(followed_id=user.id).count()
    following_count = Follow.query.filter_by(follower_id=user.id).count()
    is_following = user.followed_by(current_user) if user.id != current_user.id else False
    is_blocking = Block.query.filter_by(blocker_id=current_user.id, blocked_id=user.id).first() is not None
    
    html = get_base_head(f"@{user.username}")
    for message, category in get_flashed_messages(with_categories=True):
        html += f'<div class="flash-message" data-message="{message}" data-category="{category}"></div>'
    
    pulse_display = "∞" if user.is_owner else user.get_pulse()
    pulse_level = user.get_pulse_level()
    post_count = len(user_posts)
    status_text = user.get_premium_status()
    
    html += f"""
    <div class="profile-header">
        <img src="{avatar_url}" class="profile-avatar">
        <h4 class="mt-2">{badge}@{user.username}</h4>
        <p class="text-secondary">Level: <span class="pulse-level">{pulse_level}</span></p>
        <div class="profile-stats">
            <div class="profile-stat"><span class="number">{pulse_display}</span><span class="label">Pulse</span></div>
            <div class="profile-stat"><span class="number">{post_count}</span><span class="label">Posts</span></div>
            <div class="profile-stat"><span class="number">{follower_count}</span><span class="label">Followers</span></div>
            <div class="profile-stat"><span class="number">{following_count}</span><span class="label">Following</span></div>
        </div>
        <div style="margin-top:12px;">
    """
    
    if user.id != current_user.id:
        if is_blocking:
            html += f'<a href="/unblock/{user.id}" class="btn btn-danger rounded-pill px-4">Unblock</a>'
        else:
            if is_following:
                html += f'<a href="/unfollow/{user.id}" class="btn btn-outline-secondary rounded-pill px-4">Unfollow</a>'
            else:
                html += f'<a href="/follow/{user.id}" class="btn btn-primary rounded-pill px-4">Follow</a>'
            html += f' <a href="/chat/{user.id}" class="btn btn-outline-secondary rounded-pill px-4"><i class="bi bi-envelope"></i> Message</a>'
            html += f' <a href="/block/{user.id}" class="btn btn-outline-danger rounded-pill px-4" onclick="return confirm(\'Block @{user.username}? They will not be able to interact with you.\')"><i class="bi bi-slash-circle"></i> Block</a>'
    
    html += f"""
        </div>
    """
    
    if user.id == current_user.id:
        html += """
        <hr style="border-color:var(--glass-border);">
        <h6>Change Profile Picture</h6>
        <form method="POST" enctype="multipart/form-data" class="d-flex gap-2 flex-wrap justify-content-center">
            <input type="file" class="form-control form-control-sm" name="avatar_file" accept="image/*" style="max-width:200px;background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;border-radius:30px;">
            <button class="btn btn-primary btn-sm rounded-pill px-3" type="submit">Upload</button>
        </form>
        <div class="mt-2"><span class="text-secondary">or</span></div>
        <form method="POST" class="d-flex gap-2 justify-content-center mt-2">
            <input type="url" class="form-control form-control-sm" name="profile_pic" placeholder="Paste image URL..." style="max-width:300px;background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;border-radius:30px;">
            <button class="btn btn-outline-secondary btn-sm rounded-pill px-3" type="submit">Set URL</button>
        </form>
        <small class="text-secondary mt-2 d-block">Right-click any image → "Copy image address"</small>
        """
    html += "</div>"
    
    if user_posts:
        html += '<div class="p-2"><h5 class="px-2">📝 Posts</h5>'
        for post in user_posts:
            linked_content = linkify_hashtags(post.content)
            tag_badges = ""
            for ph in post.hashtags:
                tag_badges += f'<a href="/hashtag/{ph.hashtag.name}" class="hashtag-link">#{ph.hashtag.name}</a>'
            html += f"""
            <div class="feed-post"><div class="d-flex justify-content-between"><div><small class="text-secondary">{post.timestamp.strftime('%b %d, %Y')}</small><p class="mb-0">{linked_content}</p>{tag_badges}<small class="text-secondary d-block">Score: {post.score}</small>{f'<br><img src="{post.image_url}" style="max-height:120px;border-radius:8px;">' if post.image_url else ''}{f'<br><video src="{post.video_url}" style="max-height:120px;border-radius:8px;" controls></video>' if post.video_url else ''}</div><a href="/" class="text-decoration-none text-secondary"><i class="bi bi-arrow-right"></i></a></div></div>"""
        html += '</div>'
    else:
        html += '<div class="glass-card p-3 text-center text-secondary">No posts yet.</div>'
        
    if user.id == current_user.id:
        saved_posts = [bm.post for bm in Bookmark.query.filter_by(user_id=current_user.id).order_by(Bookmark.timestamp.desc()).all() if not bm.post.hidden]
        if saved_posts:
            html += '<div class="p-2 mt-3"><h5 class="px-2">📌 Saved Posts</h5>'
            for post in saved_posts:
                if is_blocked(current_user, post.author):
                    continue
                linked_content = linkify_hashtags(post.content)
                html += f'<div class="feed-post"><p>{linked_content}</p><small class="text-secondary">Saved {post.timestamp.strftime("%b %d")}</small></div>'
            html += '</div>'
        else:
            html += '<div class="glass-card p-3 text-center text-secondary mt-3">You haven\'t saved any posts yet.</div>'
    
    html += get_base_foot()
    return html

# --- Leaderboard ---
@app.route('/leaderboard')
@login_required
def leaderboard():
    users = User.query.filter_by(is_owner=False).all()
    blocked_ids = get_blocked_ids(current_user)
    users = [u for u in users if u.id not in blocked_ids]
    sorted_users = sorted(users, key=lambda u: u.get_pulse(), reverse=True)
    html = get_base_head("Leaderboard")
    html += '<div class="p-3"><h4 class="mb-3">🏆 Pulse Leaderboard</h4>'
    if not sorted_users:
        html += '<p class="text-secondary">No users to display yet.</p>'
    for idx, user in enumerate(sorted_users, 1):
        medal = "🥇" if idx == 1 else "🥈" if idx == 2 else "🥉" if idx == 3 else f"{idx}."
        avatar_url = get_avatar_url(user, 36)
        badge = render_badge(user)
        post_count = len(user.posts)
        founder_star = ' ⭐' if user.is_founding_member() else ''
        pulse_level = user.get_pulse_level()
        pulse_display = "∞" if user.is_owner else user.get_pulse()
        html += f"""
        <div class="lb-item"><span style="min-width:40px;font-weight:700;">{medal}</span><img src="{avatar_url}" class="post-avatar" style="width:36px;height:36px;"><a href="/profile/{user.id}" class="flex-grow-1 fw-semibold text-decoration-none" style="color:var(--text-primary);">{badge}{user.username}{founder_star}</a><span class="badge bg-secondary rounded-pill me-1">{post_count}</span><span class="badge bg-primary rounded-pill">Pulse {pulse_display}</span><span class="badge bg-info rounded-pill ms-1">{pulse_level}</span></div>"""
    html += "</div>" + get_base_foot()
    return html

# --- Settings ---
@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    if request.method == 'POST':
        password = request.form.get('owner_password')
        if password == 'awande2013':
            if not current_user.is_owner:
                current_user.is_owner = True
                db.session.commit()
                flash('✅ Owner mode activated! Infinite Pulse and hidden from leaderboard.', 'success')
            else:
                flash('👑 You are already the owner!', 'info')
            return redirect(url_for('settings'))
        else:
            flash('❌ Incorrect owner password. Try again.', 'error')
            return redirect(url_for('settings'))
    html = get_base_head("Settings")
    for message, category in get_flashed_messages(with_categories=True):
        html += f'<div class="flash-message" data-message="{message}" data-category="{category}"></div>'
    html += """
    <div class="settings-card">
        <h5><i class="bi bi-gear"></i> Settings</h5>
        <hr style="border-color:var(--glass-border);">
    """
    if current_user.is_owner:
        html += """
        <div class="alert alert-success" role="alert" style="background:rgba(34,197,94,0.1);border:1px solid #22c55e;border-radius:12px;padding:12px;color:#22c55e;">
            <i class="bi bi-check-circle-fill"></i> <strong>Owner Mode is ACTIVE.</strong><br>
            You have infinite Pulse (∞) and are hidden from the leaderboard.
            <br><a href="/admin/reports" class="btn btn-sm btn-outline-light mt-2">🛡️ Go to Moderation Dashboard</a>
        </div>
        """
    else:
        html += """
        <p>Enter the owner password to activate <strong>Owner Mode</strong>.</p>
        <p class="text-secondary small">Owner Mode gives you infinite Pulse and hides you from the leaderboard.</p>
        <form method="POST">
            <div class="mb-3">
                <label for="owner_password" class="form-label">Owner Password</label>
                <input type="password" class="form-control" id="owner_password" name="owner_password" placeholder="Enter owner password..." required style="background:rgba(0,0,0,0.3);border:1px solid var(--glass-border);color:#fff;border-radius:30px;">
            </div>
            <button type="submit" class="btn btn-primary">Activate Owner Mode</button>
        </form>
        """
    html += """
        <hr style="border-color:var(--glass-border);">
        <a href="/" class="btn btn-outline-secondary btn-sm">← Back to Feed</a>
    </div>
    """
    html += get_base_foot()
    return html

# --- Inbox ---
@app.route('/inbox')
@login_required
def inbox():
    blocked_ids = get_blocked_ids(current_user)
    sent_to = db.session.query(Message.receiver_id).filter_by(sender_id=current_user.id).distinct().all()
    received_from = db.session.query(Message.sender_id).filter_by(receiver_id=current_user.id).distinct().all()
    user_ids = set([id for (id,) in sent_to] + [id for (id,) in received_from])
    user_ids = [uid for uid in user_ids if uid not in blocked_ids]
    chat_users = User.query.filter(User.id.in_(user_ids)).all() if user_ids else []
    chats = []
    for user in chat_users:
        last_msg = Message.query.filter(
            ((Message.sender_id == current_user.id) & (Message.receiver_id == user.id)) |
            ((Message.sender_id == user.id) & (Message.receiver_id == current_user.id))
        ).order_by(Message.timestamp.desc()).first()
        if not last_msg:
            continue
        unread = Message.query.filter_by(receiver_id=current_user.id, sender_id=user.id, is_read=False).count()
        chats.append({'user': user, 'last_msg': last_msg, 'unread': unread})
    chats.sort(key=lambda x: x['last_msg'].timestamp if x['last_msg'] else datetime.min, reverse=True)
    html = get_base_head("Inbox")
    html += '<div class="p-2"><h5 class="mb-3">💬 Messages</h5>'
    if not chats:
        html += '<p class="text-secondary text-center py-4">No conversations yet. <br>Visit someone\'s profile and click "Message".</p>'
    else:
        for chat in chats:
            user = chat['user']
            avatar = get_avatar_url(user, 36)
            badge = render_badge(user)
            last_text = chat['last_msg'].content[:50] + '...' if chat['last_msg'] and len(chat['last_msg'].content) > 50 else (chat['last_msg'].content if chat['last_msg'] else 'No messages')
            time_str = chat['last_msg'].timestamp.strftime('%I:%M %p') if chat['last_msg'] else ''
            unread_class = 'fw-bold' if chat['unread'] > 0 else ''
            html += f"""
            <a href="/chat/{user.id}" class="inbox-item">
                <img src="{avatar}" class="post-avatar" style="width:36px;height:36px;">
                <div class="flex-grow-1">
                    <span class="{unread_class}">{badge}{user.username}</span>
                    <div class="text-secondary" style="font-size:0.85rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:200px;">
                        {last_text}
                    </div>
                </div>
                <div class="text-secondary" style="font-size:0.7rem;text-align:right;">
                    {time_str}
                    {f'<span class="badge bg-danger rounded-pill">{chat["unread"]}</span>' if chat["unread"] > 0 else ''}
                </div>
            </a>
            """
    html += '</div>' + get_base_foot()
    return html

# --- Chat ---
@app.route('/chat/<int:user_id>', methods=['GET', 'POST'])
@login_required
def chat(user_id):
    other_user = User.query.get_or_404(user_id)
    if other_user.id == current_user.id:
        flash('You cannot message yourself!', 'error')
        return redirect(url_for('inbox'))
    if is_blocked(current_user, other_user):
        flash('You cannot chat with this user.', 'error')
        return redirect(url_for('inbox'))
    
    # Mark messages as read
    unread_msgs = Message.query.filter_by(receiver_id=current_user.id, sender_id=other_user.id, is_read=False).all()
    for msg in unread_msgs:
        msg.is_read = True
    db.session.commit()
    
    # Get conversation
    messages = Message.query.filter(
        ((Message.sender_id == current_user.id) & (Message.receiver_id == other_user.id)) |
        ((Message.sender_id == other_user.id) & (Message.receiver_id == current_user.id))
    ).order_by(Message.timestamp.asc()).all()
    
    html = get_base_head(f"Chat with @{other_user.username}")
    avatar = get_avatar_url(other_user, 36)
    html += f"""
    <div class="glass-card p-3" style="margin-bottom:12px;display:flex;align-items:center;gap:12px;">
        <a href="/inbox" class="text-secondary"><i class="bi bi-arrow-left fs-5"></i></a>
        <img src="{avatar}" class="post-avatar" style="width:36px;height:36px;">
        <div><strong>{other_user.username}</strong><div style="font-size:0.7rem;color:var(--text-secondary);">Last active: {other_user.premium_since.strftime('%b %d') if other_user.premium_since else 'Recently'}</div></div>
    </div>
    <div class="chat-container" id="chatMessages" data-user-id="{other_user.id}" style="padding: 12px 16px; display: flex; flex-direction: column; gap: 4px; min-height: 300px; max-height: 500px; overflow-y: auto;">
    """
    if messages:
        for msg in messages:
            is_sent = msg.sender_id == current_user.id
            time_str = msg.timestamp.strftime('%I:%M %p')
            html += f"""
            <div class="chat-message {'sent' if is_sent else 'received'}" style="align-self: {'flex-end' if is_sent else 'flex-start'}; max-width: 80%;">
                {msg.content}
                <span class="time">{time_str}</span>
            </div>
            """
    else:
        html += '<p class="text-secondary text-center py-4">No messages yet. Say hello!</p>'
    html += f"""
    </div>
    <div id="typing-indicator" class="typing-indicator"></div>
    <div class="glass-card p-3" style="position:sticky;bottom:0;border-top:1px solid var(--glass-border);">
        <form id="chatForm" data-receiver-id="{other_user.id}" class="d-flex gap-2">
            <input type="text" class="form-control composer-input" name="content" placeholder="Type a message..." required style="flex:1;">
            <button class="btn btn-primary rounded-pill px-4" type="submit"><i class="bi bi-send"></i> Send</button>
        </form>
    </div>
    <script>
        (function() {{
            var chatContainer = document.getElementById('chatMessages');
            var form = document.getElementById('chatForm');
            var input = form.querySelector('input[name="content"]');
            var typingDiv = document.getElementById('typing-indicator');
            var receiverId = form.dataset.receiverId;
            chatContainer.scrollTop = chatContainer.scrollHeight;
            form.addEventListener('submit', function(e) {{
                e.preventDefault();
                var content = input.value.trim();
                if (!content) return;
                socket.emit('send_message', {{
                    receiver_id: parseInt(receiverId),
                    content: content
                }});
                input.value = '';
            }});
            input.addEventListener('input', function() {{
                clearTimeout(window.typingTimeout);
                socket.emit('typing', {{
                    receiver_id: parseInt(receiverId),
                    typing: true
                }});
                window.typingTimeout = setTimeout(function() {{
                    socket.emit('typing', {{
                        receiver_id: parseInt(receiverId),
                        typing: false
                    }});
                }}, 1000);
            }});
            input.addEventListener('blur', function() {{
                socket.emit('typing', {{
                    receiver_id: parseInt(receiverId),
                    typing: false
                }});
            }});
        }})();
    </script>
    """
    html += get_base_foot()
    return html

# --- Unread count ---
@app.route('/unread_count')
@login_required
def unread_count():
    blocked_ids = get_blocked_ids(current_user)
    query = Message.query.filter_by(receiver_id=current_user.id, is_read=False)
    if blocked_ids:
        query = query.filter(~Message.sender_id.in_(blocked_ids))
    count = query.count()
    return jsonify({"count": count})

# --- Edit / Delete Post & Comment ---
@app.route('/edit_post/<int:post_id>', methods=['POST'])
@login_required
def edit_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author != current_user:
        return jsonify({"error": "Not your post!"}), 403
    if is_blocked(current_user, post.author):
        return jsonify({"error": "Blocked user."}), 403
    data = request.get_json()
    if not data or not data.get('content').strip():
        return jsonify({"error": "Cannot be empty!"}), 400
    post.content = data['content'].strip()
    db.session.commit()
    PostHashtag.query.filter_by(post_id=post.id).delete()
    tag_names = extract_hashtags(post.content)
    for tag_name in tag_names:
        tag_name = tag_name.lower()
        hashtag = Hashtag.query.filter_by(name=tag_name).first()
        if not hashtag:
            hashtag = Hashtag(name=tag_name)
            db.session.add(hashtag)
            db.session.commit()
        post_tag = PostHashtag(post_id=post.id, hashtag_id=hashtag.id)
        db.session.add(post_tag)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/delete_post/<int:post_id>', methods=['POST'])
@login_required
def delete_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author != current_user:
        return jsonify({"error": "Not your post!"}), 403
    if is_blocked(current_user, post.author):
        return jsonify({"error": "Blocked user."}), 403
    if post.image_url:
        try:
            filepath = post.image_url.lstrip('/')
            if os.path.exists(filepath):
                os.remove(filepath)
        except:
            pass
    if post.video_url:
        try:
            filepath = post.video_url.lstrip('/')
            if os.path.exists(filepath):
                os.remove(filepath)
        except:
            pass
    db.session.delete(post)
    db.session.commit()
    return jsonify({"success": True})

@app.route('/edit_comment/<int:comment_id>', methods=['POST'])
@login_required
def edit_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    if comment.author != current_user:
        return jsonify({"error": "Not your comment!"}), 403
    if is_blocked(current_user, comment.author):
        return jsonify({"error": "Blocked user."}), 403
    data = request.get_json()
    if not data or not data.get('content').strip():
        return jsonify({"error": "Cannot be empty!"}), 400
    comment.content = data['content'].strip()
    db.session.commit()
    return jsonify({"success": True})

@app.route('/delete_comment/<int:comment_id>', methods=['POST'])
@login_required
def delete_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    if comment.author != current_user:
        return jsonify({"error": "Not your comment!"}), 403
    if is_blocked(current_user, comment.author):
        return jsonify({"error": "Blocked user."}), 403
    db.session.delete(comment)
    db.session.commit()
    return jsonify({"success": True})

# --- Vote ---
@app.route('/vote/<int:post_id>/<direction>')
@login_required
def vote(post_id, direction):
    post = Post.query.get_or_404(post_id)
    if post.author == current_user:
        return jsonify({"error": "You cannot vote on your own post!"}), 400
    if is_blocked(current_user, post.author):
        return jsonify({"error": "You cannot interact with this user."}), 400
    if post.hidden:
        return jsonify({"error": "This post is hidden and cannot be voted on."}), 400

    existing_vote = Vote.query.filter_by(user_id=current_user.id, post_id=post_id).first()
    user_vote = 0

    if direction == 'up':
        if existing_vote:
            if existing_vote.value == 1:
                db.session.delete(existing_vote)
                post.score -= 1
                user_vote = 0
            else:
                existing_vote.value = 1
                post.score += 2
                user_vote = 1
                create_notification(post.author.id, current_user.id, 'like', post_id=post.id)
        else:
            db.session.add(Vote(user_id=current_user.id, post_id=post_id, value=1))
            post.score += 1
            user_vote = 1
            create_notification(post.author.id, current_user.id, 'like', post_id=post.id)
    else:  # down
        if existing_vote:
            if existing_vote.value == -1:
                db.session.delete(existing_vote)
                post.score += 1
                user_vote = 0
            else:
                existing_vote.value = -1
                post.score -= 2
                user_vote = -1
        else:
            db.session.add(Vote(user_id=current_user.id, post_id=post_id, value=-1))
            post.score -= 1
            user_vote = -1

    db.session.commit()
    return jsonify({"success": True, "score": post.score, "user_vote": user_vote})

# --- Comment ---
@app.route('/comment/<int:post_id>', methods=['POST'])
@login_required
def add_comment(post_id):
    post = Post.query.get_or_404(post_id)
    if post.hidden:
        flash('Cannot comment on a hidden post.', 'error')
        return redirect(url_for('home'))
    if is_blocked(current_user, post.author):
        flash('You cannot comment on this user\'s posts.', 'error')
        return redirect(url_for('home'))

    content = request.form.get('comment')
    if content and content.strip():
        new_comment = Comment(content=content.strip(), author=current_user, post_id=post_id)
        db.session.add(new_comment)
        db.session.commit()
        create_notification(post.author.id, current_user.id, 'comment', post_id=post.id, comment_id=new_comment.id)
        flash('💬 Comment added!', 'success')
    else:
        flash('Comment cannot be empty.', 'error')
    return redirect(url_for('home'))

# --- Check username ---
@app.route('/check_username')
def check_username():
    username = request.args.get('username')
    if not username:
        return jsonify({"available": False})
    user = User.query.filter_by(username=username).first()
    return jsonify({"available": user is None})

# --- Register (full) ---
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')
        terms = request.form.get('terms')
        if not username or not password:
            flash('Please fill in all fields.', 'error')
            return redirect(url_for('register'))
        if password != confirm_password:
            flash('Passwords do not match!', 'error')
            return redirect(url_for('register'))
        if not terms:
            flash('You must agree to the Terms & Conditions.', 'error')
            return redirect(url_for('register'))
        if len(username) < 3:
            flash('Username must be at least 3 characters.', 'error')
            return redirect(url_for('register'))
        if len(password) < 6:
            flash('Password must be at least 6 characters.', 'error')
            return redirect(url_for('register'))
        if User.query.filter_by(username=username).first():
            flash('Username already taken!', 'error')
            return redirect(url_for('register'))
        user_count = User.query.count()
        is_founding = user_count < 100
        order_number = user_count + 1
        hashed = generate_password_hash(password, method='pbkdf2:sha256')
        new_user = User(username=username, password=hashed)
        if is_founding:
            new_user.signup_order = order_number
            new_user.is_premium = True
            new_user.premium_expiry = datetime.utcnow() + timedelta(days=30)
            new_user.premium_since = datetime.utcnow()
            flash(f'⭐ You\'re a Founding Member! 30-day free Premium. (User #{order_number})', 'success')
        else:
            flash('Account created! Please log in.', 'success')
        db.session.add(new_user)
        db.session.commit()
        return redirect(url_for('login'))
    user_count = User.query.count()
    spots_left = max(0, 100 - user_count)
    return f"""
    <!DOCTYPE html>
    <html>
    <head><title>Nexus Pulse - Register</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.0/font/bootstrap-icons.css">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: 'Inter', -apple-system, sans-serif;
            min-height: 100vh;
            background: radial-gradient(ellipse at top left, #1a0b3a, #0a0618);
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 20px;
        }}
        .register-container {{ max-width: 440px; width: 100%; animation: fadeUp 0.6s ease-out; }}
        @keyframes fadeUp {{ from {{ opacity: 0; transform: translateY(30px); }} to {{ opacity: 1; transform: translateY(0); }} }}
        .brand-logo {{ text-align: center; margin-bottom: 32px; }}
        .brand-logo h1 {{ color: #fff; font-size: 2.2rem; font-weight: 800; letter-spacing: -0.5px; }}
        .brand-logo h1 i {{ color: #8b5cf6; }}
        .brand-logo p {{ color: #94a3b8; font-size: 0.9rem; margin-top: 4px; }}
        .register-card {{
            background: rgba(255,255,255,0.04);
            backdrop-filter: blur(20px);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 24px;
            padding: 32px;
            box-shadow: 0 25px 60px rgba(0,0,0,0.6);
        }}
        .register-card h2 {{ color: #fff; font-size: 1.6rem; font-weight: 700; margin-bottom: 4px; }}
        .register-card .subtitle {{ color: #94a3b8; font-size: 0.9rem; margin-bottom: 24px; }}
        .form-group {{ margin-bottom: 18px; }}
        .form-group label {{ color: #e2e8f0; font-size: 0.85rem; font-weight: 600; display: block; margin-bottom: 6px; }}
        .form-group .input-wrapper {{ position: relative; }}
        .form-group .input-wrapper i {{ position: absolute; left: 14px; top: 50%; transform: translateY(-50%); color: #64748b; font-size: 1.1rem; }}
        .form-control {{
            background: rgba(255,255,255,0.06);
            border: 1px solid rgba(255,255,255,0.1);
            border-radius: 12px;
            padding: 12px 16px 12px 44px;
            color: #fff;
            font-size: 0.95rem;
            transition: all 0.3s ease;
            width: 100%;
        }}
        .form-control:focus {{ outline: none; border-color: #8b5cf6; background: rgba(255,255,255,0.08); box-shadow: 0 0 0 4px rgba(139,92,246,0.15); }}
        .form-control::placeholder {{ color: #64748b; }}
        .form-control.password-field {{ padding-right: 44px; }}
        .toggle-password {{ position: absolute; right: 14px; top: 50%; transform: translateY(-50%); background: none; border: none; color: #64748b; cursor: pointer; font-size: 1.1rem; padding: 4px; }}
        .toggle-password:hover {{ color: #94a3b8; }}
        .password-strength {{ margin-top: 8px; display: flex; gap: 6px; }}
        .password-strength .bar {{ flex: 1; height: 4px; border-radius: 4px; background: rgba(255,255,255,0.08); transition: all 0.3s ease; }}
        .password-strength .bar.active.weak {{ background: #ef4444; }}
        .password-strength .bar.active.medium {{ background: #f59e0b; }}
        .password-strength .bar.active.strong {{ background: #22c55e; }}
        .password-strength-text {{ font-size: 0.7rem; color: #94a3b8; margin-top: 4px; }}
        .username-status {{ font-size: 0.8rem; margin-top: 4px; min-height: 20px; }}
        .username-status.available {{ color: #22c55e; }}
        .username-status.taken {{ color: #ef4444; }}
        .username-status.checking {{ color: #f59e0b; }}
        .checkbox-group {{ display: flex; align-items: flex-start; gap: 10px; margin: 16px 0; }}
        .checkbox-group input[type="checkbox"] {{ margin-top: 3px; accent-color: #8b5cf6; width: 18px; height: 18px; cursor: pointer; flex-shrink: 0; }}
        .checkbox-group label {{ color: #94a3b8; font-size: 0.85rem; cursor: pointer; }}
        .checkbox-group label a {{ color: #8b5cf6; text-decoration: none; }}
        .checkbox-group label a:hover {{ text-decoration: underline; }}
        .btn-primary {{ background: #8b5cf6; border: none; border-radius: 12px; padding: 14px; font-weight: 700; font-size: 1rem; color: #fff; width: 100%; transition: all 0.3s ease; cursor: pointer; }}
        .btn-primary:hover {{ background: #7c3aed; transform: translateY(-2px); box-shadow: 0 8px 30px rgba(139,92,246,0.3); }}
        .divider {{ display: flex; align-items: center; gap: 16px; margin: 20px 0; }}
        .divider::before, .divider::after {{ content: ''; flex: 1; height: 1px; background: rgba(255,255,255,0.08); }}
        .divider span {{ color: #64748b; font-size: 0.8rem; }}
        .social-buttons {{ display: flex; gap: 12px; }}
        .social-buttons button {{ flex: 1; padding: 10px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.08); background: rgba(255,255,255,0.04); color: #e2e8f0; font-weight: 600; font-size: 0.85rem; transition: all 0.3s ease; cursor: pointer; display: flex; align-items: center; justify-content: center; gap: 8px; }}
        .social-buttons button:hover {{ background: rgba(255,255,255,0.08); border-color: rgba(255,255,255,0.15); }}
        .login-link {{ text-align: center; margin-top: 20px; color: #94a3b8; font-size: 0.9rem; }}
        .login-link a {{ color: #8b5cf6; text-decoration: none; font-weight: 600; }}
        .login-link a:hover {{ text-decoration: underline; }}
        .founding-badge {{ display: inline-flex; align-items: center; gap: 6px; background: linear-gradient(135deg, #fbbf24, #f59e0b); color: #0f0a1a; padding: 4px 14px; border-radius: 50px; font-size: 0.7rem; font-weight: 700; margin-bottom: 12px; }}
        .toast-container {{ position: fixed; top: 20px; right: 20px; z-index: 9999; max-width: 380px; }}
        .toast-custom {{ background: #1e293b; color: #f8fafc; border-radius: 16px; padding: 14px 20px; margin-bottom: 10px; box-shadow: 0 10px 40px rgba(0,0,0,0.3); transform: translateX(120%); opacity: 0; transition: all 0.4s cubic-bezier(0.34, 1.56, 0.64, 1); font-size: 0.9rem; border-left: 4px solid #8b5cf6; }}
        .toast-custom.show {{ transform: translateX(0); opacity: 1; }}
        .toast-custom.success {{ border-left-color: #22c55e; }}
        .toast-custom.error {{ border-left-color: #ef4444; }}
        @media (max-width:480px){{ .register-card {{ padding: 24px 20px; }} .brand-logo h1 {{ font-size: 1.8rem; }} .social-buttons {{ flex-direction: column; }} }}
    </style>
    </head>
    <body>
        <div class="toast-container" id="toastContainer"></div>
        <div class="register-container">
            <div class="brand-logo">
                <h1><i class="bi bi-heart-pulse"></i> Nexus Pulse</h1>
                <p>The Heartbeat of Social.</p>
            </div>
            <div class="register-card">
                <div class="d-flex align-items-center justify-content-between">
                    <div><h2>Create Account</h2><p class="subtitle">Join the next generation of social.</p></div>
                    <div class="founding-badge"><i class="bi bi-stars"></i> {spots_left} spots left!</div>
                </div>
                <form method="POST" id="registerForm" novalidate>
                    <div class="form-group">
                        <label for="username">Username</label>
                        <div class="input-wrapper">
                            <i class="bi bi-person"></i>
                            <input type="text" class="form-control" id="username" name="username" placeholder="Choose a unique username" required minlength="3">
                        </div>
                        <div class="username-status" id="usernameStatus"></div>
                    </div>
                    <div class="form-group">
                        <label for="password">Password</label>
                        <div class="input-wrapper">
                            <i class="bi bi-lock"></i>
                            <input type="password" class="form-control password-field" id="password" name="password" placeholder="Create a strong password" required minlength="6">
                            <button type="button" class="toggle-password" onclick="togglePassword('password')">
                                <i class="bi bi-eye"></i>
                            </button>
                        </div>
                        <div class="password-strength" id="passwordStrength">
                            <div class="bar" id="pwdBar1"></div><div class="bar" id="pwdBar2"></div>
                            <div class="bar" id="pwdBar3"></div><div class="bar" id="pwdBar4"></div>
                        </div>
                        <div class="password-strength-text" id="pwdStrengthText">Password must be at least 6 characters</div>
                    </div>
                    <div class="form-group">
                        <label for="confirmPassword">Confirm Password</label>
                        <div class="input-wrapper">
                            <i class="bi bi-check-circle"></i>
                            <input type="password" class="form-control password-field" id="confirmPassword" name="confirm_password" placeholder="Confirm your password" required>
                            <button type="button" class="toggle-password" onclick="togglePassword('confirmPassword')">
                                <i class="bi bi-eye"></i>
                            </button>
                        </div>
                        <div id="passwordMatch" style="font-size:0.8rem;margin-top:4px;min-height:20px;"></div>
                    </div>
                    <div class="checkbox-group">
                        <input type="checkbox" id="terms" name="terms" required>
                        <label for="terms">I agree to the <a href="#">Terms of Service</a> and <a href="#">Privacy Policy</a></label>
                    </div>
                    <button type="submit" class="btn-primary" id="signupBtn">Create Account</button>
                </form>
                <div class="divider"><span>or continue with</span></div>
                <div class="social-buttons">
                    <button onclick="alert('Demo: Social login coming soon!')"><i class="bi bi-google"></i> Google</button>
                    <button onclick="alert('Demo: Social login coming soon!')"><i class="bi bi-apple"></i> Apple</button>
                </div>
                <div class="login-link">Already have an account? <a href="/login">Log In</a></div>
            </div>
        </div>
        <script>
            function showToast(message, category) {{
                const container = document.getElementById('toastContainer');
                const toast = document.createElement('div');
                toast.className = `toast-custom ${{category}}`;
                toast.textContent = message;
                container.appendChild(toast);
                setTimeout(() => toast.classList.add('show'), 10);
                setTimeout(() => {{ toast.classList.remove('show'); setTimeout(() => toast.remove(), 500); }}, 4000);
            }}
            document.addEventListener('DOMContentLoaded', function() {{
                document.querySelectorAll('.flash-message').forEach(f => showToast(f.dataset.message, f.dataset.category));
            }});
            function togglePassword(id) {{
                const field = document.getElementById(id);
                const icon = field.parentElement.querySelector('.toggle-password i');
                if (field.type === 'password') {{ field.type = 'text'; icon.className = 'bi bi-eye-slash'; }}
                else {{ field.type = 'password'; icon.className = 'bi bi-eye'; }}
            }}
            const usernameInput = document.getElementById('username');
            const usernameStatus = document.getElementById('usernameStatus');
            let usernameTimeout;
            usernameInput.addEventListener('input', function() {{
                clearTimeout(usernameTimeout);
                const username = this.value.trim();
                if (username.length < 3) {{
                    usernameStatus.className = 'username-status';
                    usernameStatus.textContent = 'Username must be at least 3 characters';
                    return;
                }}
                usernameStatus.className = 'username-status checking';
                usernameStatus.textContent = 'Checking availability...';
                usernameTimeout = setTimeout(function() {{
                    fetch('/check_username?username=' + encodeURIComponent(username))
                        .then(response => response.json())
                        .then(data => {{
                            if (data.available) {{
                                usernameStatus.className = 'username-status available';
                                usernameStatus.innerHTML = '✅ Username is available!';
                            }} else {{
                                usernameStatus.className = 'username-status taken';
                                usernameStatus.innerHTML = '❌ Username is already taken';
                            }}
                        }}).catch(() => {{}});
                }}, 300);
            }});
            document.getElementById('password').addEventListener('input', function() {{
                const pwd = this.value;
                const bars = [document.getElementById('pwdBar1'),document.getElementById('pwdBar2'),document.getElementById('pwdBar3'),document.getElementById('pwdBar4')];
                const text = document.getElementById('pwdStrengthText');
                let score = 0;
                if (pwd.length >= 6) score++;
                if (pwd.length >= 10) score++;
                if (/[A-Z]/.test(pwd) && /[a-z]/.test(pwd)) score++;
                if (/\\d/.test(pwd) && /[^A-Za-z0-9]/.test(pwd)) score++;
                bars.forEach((bar, i) => {{
                    bar.className = 'bar';
                    if (i < score) {{
                        bar.classList.add('active');
                        if (score <= 2) bar.classList.add('weak');
                        else if (score === 3) bar.classList.add('medium');
                        else if (score >= 4) bar.classList.add('strong');
                    }}
                }});
                if (pwd.length === 0) text.textContent = 'Password must be at least 6 characters';
                else if (score <= 2) text.textContent = 'Weak password – add more characters, uppercase, numbers, or symbols';
                else if (score === 3) text.textContent = 'Medium password – almost there!';
                else if (score >= 4) text.textContent = '✅ Strong password!';
            }});
            document.getElementById('confirmPassword').addEventListener('input', function() {{
                const pwd = document.getElementById('password').value;
                const confirm = this.value;
                const matchEl = document.getElementById('passwordMatch');
                if (confirm.length === 0) {{ matchEl.textContent = ''; matchEl.style.color = ''; }}
                else if (pwd === confirm) {{ matchEl.textContent = '✅ Passwords match!'; matchEl.style.color = '#22c55e'; }}
                else {{ matchEl.textContent = '❌ Passwords do not match!'; matchEl.style.color = '#ef4444'; }}
            }});
            document.getElementById('registerForm').addEventListener('submit', function(e) {{
                const pwd = document.getElementById('password').value;
                const confirm = document.getElementById('confirmPassword').value;
                const terms = document.getElementById('terms').checked;
                if (pwd !== confirm) {{ e.preventDefault(); showToast('Passwords do not match!', 'error'); return; }}
                if (!terms) {{ e.preventDefault(); showToast('You must agree to the Terms & Conditions.', 'error'); return; }}
            }});
        </script>
        <div style="display:none;">
            {''.join([f'<div class="flash-message" data-message="{msg}" data-category="{cat}"></div>' for msg, cat in get_flashed_messages(with_categories=True)])}
        </div>
    </body>
    </html>
    """

# --- Login ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        remember = request.form.get('remember')
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password, password):
            login_user(user, remember=bool(remember))
            flash('Welcome back!', 'success')
            return redirect(url_for('home'))
        flash('Invalid username or password.', 'error')
        return redirect(url_for('login'))
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Nexus Pulse - Login</title>
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
        <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.0/font/bootstrap-icons.css">
        <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
        <style>
            * { margin: 0; padding: 0; box-sizing: border-box; }
            body {
                font-family: 'Inter', -apple-system, sans-serif;
                min-height: 100vh;
                background: radial-gradient(ellipse at top left, #1a0b3a, #0a0618);
                display: flex;
                align-items: center;
                justify-content: center;
                padding: 20px;
            }
            .login-container { max-width: 420px; width: 100%; animation: fadeUp 0.6s ease-out; }
            @keyframes fadeUp { from { opacity: 0; transform: translateY(30px); } to { opacity: 1; transform: translateY(0); } }
            .brand-logo { text-align: center; margin-bottom: 32px; }
            .brand-logo h1 { color: #fff; font-size: 2.2rem; font-weight: 800; letter-spacing: -0.5px; }
            .brand-logo h1 i { color: #8b5cf6; }
            .brand-logo p { color: #94a3b8; font-size: 0.9rem; margin-top: 4px; }
            .login-card {
                background: rgba(255,255,255,0.04);
                backdrop-filter: blur(20px);
                border: 1px solid rgba(255,255,255,0.08);
                border-radius: 24px;
                padding: 32px;
                box-shadow: 0 25px 60px rgba(0,0,0,0.6);
            }
            .login-card h2 { color: #fff; font-size: 1.6rem; font-weight: 700; margin-bottom: 4px; }
            .login-card .subtitle { color: #94a3b8; font-size: 0.9rem; margin-bottom: 24px; }
            .form-group { margin-bottom: 18px; }
            .form-group label { color: #e2e8f0; font-size: 0.85rem; font-weight: 600; display: block; margin-bottom: 6px; }
            .form-group .input-wrapper { position: relative; }
            .form-group .input-wrapper i { position: absolute; left: 14px; top: 50%; transform: translateY(-50%); color: #64748b; font-size: 1.1rem; }
            .form-control {
                background: rgba(255,255,255,0.06);
                border: 1px solid rgba(255,255,255,0.1);
                border-radius: 12px;
                padding: 12px 16px 12px 44px;
                color: #fff;
                font-size: 0.95rem;
                transition: all 0.3s ease;
                width: 100%;
            }
            .form-control:focus { outline: none; border-color: #8b5cf6; background: rgba(255,255,255,0.08); box-shadow: 0 0 0 4px rgba(139,92,246,0.15); }
            .form-control::placeholder { color: #64748b; }
            .form-control.password-field { padding-right: 44px; }
            .toggle-password { position: absolute; right: 14px; top: 50%; transform: translateY(-50%); background: none; border: none; color: #64748b; cursor: pointer; font-size: 1.1rem; padding: 4px; }
            .toggle-password:hover { color: #94a3b8; }
            .form-options { display: flex; justify-content: space-between; align-items: center; margin: 16px 0 20px 0; }
            .form-options .checkbox-group { display: flex; align-items: center; gap: 8px; }
            .form-options .checkbox-group input[type="checkbox"] { accent-color: #8b5cf6; width: 16px; height: 16px; cursor: pointer; }
            .form-options .checkbox-group label { color: #94a3b8; font-size: 0.85rem; cursor: pointer; }
            .form-options a { color: #8b5cf6; text-decoration: none; font-size: 0.85rem; font-weight: 500; }
            .form-options a:hover { text-decoration: underline; }
            .btn-primary { background: #8b5cf6; border: none; border-radius: 12px; padding: 14px; font-weight: 700; font-size: 1rem; color: #fff; width: 100%; transition: all 0.3s ease; cursor: pointer; }
            .btn-primary:hover { background: #7c3aed; transform: translateY(-2px); box-shadow: 0 8px 30px rgba(139,92,246,0.3); }
            .divider { display: flex; align-items: center; gap: 16px; margin: 20px 0; }
            .divider::before, .divider::after { content: ''; flex: 1; height: 1px; background: rgba(255,255,255,0.08); }
            .divider span { color: #64748b; font-size: 0.8rem; }
            .social-buttons { display: flex; gap: 12px; }
            .social-buttons button { flex: 1; padding: 10px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.08); background: rgba(255,255,255,0.04); color: #e2e8f0; font-weight: 600; font-size: 0.85rem; transition: all 0.3s ease; cursor: pointer; display: flex; align-items: center; justify-content: center; gap: 8px; }
            .social-buttons button:hover { background: rgba(255,255,255,0.08); border-color: rgba(255,255,255,0.15); }
            .register-link { text-align: center; margin-top: 20px; color: #94a3b8; font-size: 0.9rem; }
            .register-link a { color: #8b5cf6; text-decoration: none; font-weight: 600; }
            .register-link a:hover { text-decoration: underline; }
            .toast-container { position: fixed; top: 20px; right: 20px; z-index: 9999; max-width: 380px; }
            .toast-custom { background: #1e293b; color: #f8fafc; border-radius: 16px; padding: 14px 20px; margin-bottom: 10px; box-shadow: 0 10px 40px rgba(0,0,0,0.3); transform: translateX(120%); opacity: 0; transition: all 0.4s cubic-bezier(0.34, 1.56, 0.64, 1); font-size: 0.9rem; border-left: 4px solid #8b5cf6; }
            .toast-custom.show { transform: translateX(0); opacity: 1; }
            .toast-custom.success { border-left-color: #22c55e; }
            .toast-custom.error { border-left-color: #ef4444; }
            @media (max-width:480px){ .login-card { padding: 24px 20px; } .brand-logo h1 { font-size: 1.8rem; } .social-buttons { flex-direction: column; } .form-options { flex-direction: column; gap: 12px; align-items: flex-start; } }
        </style>
    </head>
    <body>
        <div class="toast-container" id="toastContainer"></div>
        <div class="login-container">
            <div class="brand-logo">
                <h1><i class="bi bi-heart-pulse"></i> Nexus Pulse</h1>
                <p>The Heartbeat of Social.</p>
            </div>
            <div class="login-card">
                <h2>Welcome Back</h2>
                <p class="subtitle">Log in to continue your journey.</p>
                <form method="POST" id="loginForm">
                    <div class="form-group">
                        <label for="username">Username</label>
                        <div class="input-wrapper"><i class="bi bi-person"></i><input type="text" class="form-control" id="username" name="username" placeholder="Enter your username" required></div>
                    </div>
                    <div class="form-group">
                        <label for="password">Password</label>
                        <div class="input-wrapper"><i class="bi bi-lock"></i><input type="password" class="form-control password-field" id="password" name="password" placeholder="Enter your password" required><button type="button" class="toggle-password" onclick="togglePassword()"><i class="bi bi-eye"></i></button></div>
                    </div>
                    <div class="form-options">
                        <div class="checkbox-group"><input type="checkbox" id="remember" name="remember"><label for="remember">Remember me</label></div>
                        <a href="#">Forgot password?</a>
                    </div>
                    <button type="submit" class="btn-primary">Log In</button>
                </form>
                <div class="divider"><span>or continue with</span></div>
                <div class="social-buttons">
                    <button onclick="alert('Demo: Social login coming soon!')"><i class="bi bi-google"></i> Google</button>
                    <button onclick="alert('Demo: Social login coming soon!')"><i class="bi bi-apple"></i> Apple</button>
                </div>
                <div class="register-link">Don't have an account? <a href="/register">Sign Up</a></div>
            </div>
        </div>
        <script>
            function showToast(message, category) {
                const container = document.getElementById('toastContainer');
                const toast = document.createElement('div');
                toast.className = `toast-custom ${category}`;
                toast.textContent = message;
                container.appendChild(toast);
                setTimeout(() => toast.classList.add('show'), 10);
                setTimeout(() => { toast.classList.remove('show'); setTimeout(() => toast.remove(), 500); }, 4000);
            }
            document.addEventListener('DOMContentLoaded', function() {
                document.querySelectorAll('.flash-message').forEach(f => showToast(f.dataset.message, f.dataset.category));
            });
            function togglePassword() {
                const field = document.getElementById('password');
                const icon = field.parentElement.querySelector('.toggle-password i');
                if (field.type === 'password') { field.type = 'text'; icon.className = 'bi bi-eye-slash'; }
                else { field.type = 'password'; icon.className = 'bi bi-eye'; }
            }
            document.getElementById('loginForm').addEventListener('keypress', function(e) {
                if (e.key === 'Enter') { e.preventDefault(); this.submit(); }
            });
        </script>
        <div style="display:none;">
            {''.join([f'<div class="flash-message" data-message="{msg}" data-category="{cat}"></div>' for msg, cat in get_flashed_messages(with_categories=True)])}
        </div>
    </body>
    </html>
    """

# --- Logout ---
@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('Logged out.', 'info')
    return '<div class="container text-center mt-5"><h3>Logged out!</h3><a href="/login" class="btn btn-primary rounded-pill px-4">Login again</a></div>'

# --- Run the app ---
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    socketio.run(app, debug=True, port=5000)
