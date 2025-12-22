# AutoMark: AI-Based Real-Time Handwritten Marks Digitization System
# Complete Flask Application - VERCEL READY VERSION

import os
import sqlite3
import re
import json
import base64
import threading
import time
import tempfile
from io import BytesIO
from datetime import datetime
from queue import Queue
from functools import wraps

# Flask Imports
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

# Third-party Imports
import openai
import cv2
import numpy as np
import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.cell.cell import MergedCell
import openpyxl.utils

# ReportLab Imports for PDF
from reportlab.lib.pagesizes import letter, A3, landscape
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch

# Optional SDK Import
try:
    import docscanner  # optional SDK
except ModuleNotFoundError:
    docscanner = None

# --- 1. CONFIGURATION & SETUP ---

app = Flask(__name__)
load_dotenv()

# Vercel Environment Detection
IS_VERCEL = bool(os.getenv("VERCEL"))

# Configure Paths based on Environment
if IS_VERCEL:
    print("🚀 Running on Vercel (Cloud Mode)")
    # Vercel only allows writing to /tmp
    UPLOAD_DIR = "/tmp/uploads"
    DB_PATH = "/tmp/automark.db"
else:
    print("💻 Running Locally")
    # Local development paths
    UPLOAD_DIR = os.path.join("static", "uploads")
    DB_PATH = "automark.db"

# Apply Configuration
app.config['SECRET_KEY'] = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["UPLOAD_FOLDER"] = UPLOAD_DIR
app.config["DB_PATH"] = DB_PATH
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size

# Create uploads directory immediately (Critical for Vercel)
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Global Processing Variables
processing_queue = Queue()
last_processed_time = 0
PROCESSING_COOLDOWN = 5  # seconds between processing
processed_hashes = {}  # Store hashes of processed documents
HASH_EXPIRY = 300  # 5 minutes before allowing same document again

# Initialize Dynamsoft Document Scanner
DYNAMSOFT_LICENSE = "DLS2eyJoYW5kc2hha2VDb2RlIjoiMjAwMDAxLTE2NDk4Mjk3OTI2MzUiLCJvcmdhbml6YXRpb25JRCI6IjIwMDAwMSIsInNlc3Npb25QYXNzd29yZCI6IndTcGR6Vm05WDJrcEQ5YUoifQ=="
document_scanner = None
if docscanner is not None:
    try:
        docscanner.initLicense(DYNAMSOFT_LICENSE)
        document_scanner = docscanner.createInstance()
        print("✅ Dynamsoft Document Scanner initialized successfully")
    except Exception as e:
        print(f"⚠️ Document Scanner init failed: {e}")
else:
    print("ℹ️ 'docscanner' module not found; document scanning features are disabled.")

def get_db_connection():
    """Get a DB connection that returns dictionary-like rows."""
    conn = sqlite3.connect(app.config["DB_PATH"])
    # This enables accessing columns by name (row['id']) AND index (row[0])
    conn.row_factory = sqlite3.Row 
    return conn

# --- 2. DATABASE SETUP ---
def init_db():
    """Initialize the database tables."""
    try:
        # Connect to the correct path (handles /tmp for Vercel)
        conn = sqlite3.connect(app.config["DB_PATH"])
        c = conn.cursor()
        
        # Users table
        c.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            teacher_id TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            id_card_photo TEXT,
            role TEXT DEFAULT 'teacher',
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )''')

        # Subjects table
        c.execute('''CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_name TEXT NOT NULL,
            subject_code TEXT UNIQUE NOT NULL,
            exam_type TEXT NOT NULL,
            max_marks INTEGER NOT NULL,
            sheet_pattern TEXT NOT NULL,
            created_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (created_by) REFERENCES users (id)
        )''')

        # Answer sheets table
        c.execute('''CREATE TABLE IF NOT EXISTS answer_sheets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            teacher_id INTEGER,
            subject_id INTEGER,
            roll_number TEXT NOT NULL,
            sheet_image TEXT NOT NULL,
            extracted_marks TEXT,
            total_marks REAL,
            uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            processed_at TIMESTAMP,
            student_name TEXT,
            FOREIGN KEY (teacher_id) REFERENCES users (id),
            FOREIGN KEY (subject_id) REFERENCES subjects (id)
        )''')
        
        # Create admin user if doesn't exist
        c.execute("SELECT * FROM users WHERE role='admin'")
        if not c.fetchone():
            admin_hash = generate_password_hash('admin123')
            c.execute('''INSERT INTO users (username, email, password_hash, teacher_id, full_name, role, status)
                         VALUES (?, ?, ?, ?, ?, ?, ?)''',
                      ('admin', 'admin@automark.com', admin_hash, 'ADMIN001', 'System Administrator', 'admin', 'approved'))
        
        conn.commit()
        conn.close()
        print(f"✅ Database initialized at {app.config['DB_PATH']}")
    except Exception as e:
        print(f"❌ Database Initialization Error: {e}")

# Call init_db immediately so tables exist on Vercel startup
init_db()


# --- 3. DECORATORS ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        conn = get_db_connection()
        # Check if the user actually exists in the current DB (it might have been wiped)
        user = conn.execute("SELECT id FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        conn.close()

        if not user:
            session.clear()
            flash('Session expired (Server Restarted). Please login again.', 'warning')
            return redirect(url_for('login'))
        
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or session.get('role') != 'admin':
            flash('Admin access required', 'error')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in {'png', 'jpg', 'jpeg', 'gif', 'pdf'}


# --- 4. OCR CLASS ---
class MarksheetOCR:
    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)
    
    def encode_image(self, image_path: str) -> str:
        with open(image_path, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode('utf-8')
    
    def convert_pdf_to_image(self, pdf_path: str) -> str:
        """Convert first page of PDF to image"""
        try:
            from pdf2image import convert_from_path
            images = convert_from_path(pdf_path, first_page=1, last_page=1)
            if images:
                image_path = pdf_path.rsplit('.', 1)[0] + '_converted.jpg'
                images[0].save(image_path, 'JPEG')
                return image_path
        except Exception as e:
            print(f"PDF conversion error: {e}")
            return pdf_path
    
    def extract_marksheet_data(self, image_path: str):
        # Convert PDF to image if needed
        if image_path.lower().endswith('.pdf'):
            image_path = self.convert_pdf_to_image(image_path)
        
        base64_image = self.encode_image(image_path)
        
        prompt = """
        Analyze this marksheet/exam result image and extract all information into a structured JSON format.
        (Your existing prompt logic here...)
        Extract the following information:
        1. Institution details (name, location, type)
        2. Student information:
        - Name (if visible)
        - Roll number (ONLY what you can CLEARLY see, no guessing)
        - Confidence score (be BRUTALLY honest)
        - Class/Group (if visible)
        3. Course information (number, name if visible)
        4. Instructor name (if visible)
        5. Date (if visible)
        6. Question-wise marks (convert fractions to decimals)
        7. Column totals (if visible)

        Return EXACTLY this JSON structure:
        {
            "institution": { "name": "...", "location": "...", "type": "..." },
            "student": { 
                "name": "...", 
                "roll_number": "...", 
                "roll_number_confidence": 0-100, 
                "class_group": "..." 
            },
            "course": { "number": "...", "name": "..." },
            "instructor": "...",
            "date": "...",
            "marks": {
                "question_1": {"A": 7.5, "B": 4.5, "C": 12.0, "D": null, "E": 22.0},
                "question_2": {"A": 21.0, "B": 5.5, "C": 1.0, "D": 8.0, "E": 4.0},
                "question_3": {"A": 6.0, "B": 21.0, "C": 2.5, "D": 3.5, "E": 9.0},
                "question_4": {"A": 18.0, "B": 6.0, "C": 3.5, "D": 11.0, "E": 7.5},
                "question_5": {"A": 23.0, "B": 18.0, "C": 4.5, "D": null, "E": 24.0},
                "question_6": {"A": 21.0, "B": 14.0, "C": null, "D": 28.0, "E": 13.0},
                "question_7": {"A": 38.0, "B": 26.0, "C": 17.0, "D": 14.0, "E": 4.5},
                "question_8": {"A": 6.0, "B": 14.0, "C": 3.0, "D": 2.5, "E": 7.0}
            },
            "totals": { "A": null, "B": null, "C": null, "D": null, "E": null }
        }
        """
        try:
            response = self.client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{base64_image}",
                                    "detail": "high"
                                }
                            }
                        ]
                    }
                ],
                max_tokens=2000,
                temperature=0.1
            )
            
            response_text = response.choices[0].message.content
            start_idx = response_text.find('{')
            end_idx = response_text.rfind('}') + 1
            json_str = response_text[start_idx:end_idx]
            
            print(json_str)
            return json.loads(json_str)
        except Exception as e:
            return {"error": f"API call failed: {str(e)}"}


# --- 5. ROUTES ---

@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = sqlite3.connect(app.config["DB_PATH"])
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE username=? AND status='approved'", (username,))
        user = c.fetchone()
        conn.close()
        
        if user and check_password_hash(user[3], password):
            session['user_id'] = user[0]
            session['username'] = user[1]
            session['role'] = user[7]
            session['full_name'] = user[5]
            flash('Login successful!', 'success')
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid credentials or account not approved', 'error')
    
    return render_template('login.html')

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form['username']
        email = request.form['email']
        password = request.form['password']
        teacher_id = request.form['teacher_id']
        full_name = request.form['full_name']
        
        id_card_photo = None
        if 'id_card_photo' in request.files:
            file = request.files['id_card_photo']
            if file and allowed_file(file.filename):
                filename = secure_filename(f"{teacher_id}_{file.filename}")
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                id_card_photo = filename
        
        password_hash = generate_password_hash(password)
        
        try:
            conn = sqlite3.connect(app.config["DB_PATH"])
            c = conn.cursor()
            c.execute('''INSERT INTO users (username, email, password_hash, teacher_id, full_name, id_card_photo) 
                         VALUES (?, ?, ?, ?, ?, ?)''',
                      (username, email, password_hash, teacher_id, full_name, id_card_photo))
            conn.commit()
            conn.close()
            flash('Registration successful! Please wait for admin approval.', 'success')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash('Username, email, or teacher ID already exists', 'error')
    
    return render_template('signup.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out', 'info')
    return redirect(url_for('index'))

@app.route('/dashboard')
@login_required
def dashboard():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    
    if session.get('role') == 'admin':
        c.execute("SELECT COUNT(*) FROM users WHERE status='pending'")
        pending_users = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM users WHERE role='teacher' AND status='approved'")
        total_teachers = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM subjects")
        total_subjects = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM answer_sheets")
        total_sheets = c.fetchone()[0]
        
        c.execute("""
            SELECT s.subject_name, COUNT(a.id) as sheet_count
            FROM subjects s
            LEFT JOIN answer_sheets a ON s.id = a.subject_id
            GROUP BY s.id
            ORDER BY sheet_count DESC
            LIMIT 5
        """)
        recent_activity = c.fetchall()
        
        stats = {
            'pending_users': pending_users,
            'total_teachers': total_teachers,
            'total_subjects': total_subjects,
            'total_sheets': total_sheets,
            'recent_activity': recent_activity
        }
        conn.close()
        return render_template('admin_dashboard.html', stats=stats)
    
    else:
        user_id = session['user_id']
        
        c.execute("SELECT COUNT(*) FROM subjects")
        my_subjects = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM answer_sheets WHERE teacher_id=?", (user_id,))
        my_sheets = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM subjects")
        total_subjects = c.fetchone()[0]
        
        c.execute("""
            SELECT SUM(total_marks) FROM answer_sheets 
            WHERE teacher_id=? AND total_marks IS NOT NULL
        """, (user_id,))
        result = c.fetchone()[0]
        total_marks_processed = result if result else 0
        
        c.execute("""
            SELECT s.subject_name, COUNT(a.id) as sheet_count
            FROM subjects s
            LEFT JOIN answer_sheets a ON s.id = a.subject_id AND a.teacher_id = ?
            GROUP BY s.id
            HAVING sheet_count > 0
            ORDER BY sheet_count DESC
            LIMIT 5
        """, (user_id,))
        recent_activity = c.fetchall()
        
        stats = {
            'my_subjects': my_subjects,
            'my_sheets': my_sheets,
            'total_subjects': total_subjects,
            'total_marks': total_marks_processed,
            'recent_activity': recent_activity
        }
        conn.close()
        return render_template('teacher_dashboard.html', stats=stats)

@app.route('/subjects')
@login_required
def subjects():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("""
        SELECT s.*, u.full_name 
        FROM subjects s 
        LEFT JOIN users u ON s.created_by = u.id 
        ORDER BY s.created_at DESC
    """)
    subjects = c.fetchall()
    conn.close()
    return render_template('subjects.html', subjects=subjects)

@app.route('/add_subject', methods=['GET', 'POST'])
@login_required
def add_subject():
    if request.method == 'POST':
        subject_name = request.form['subject_name']
        subject_code = request.form['subject_code']
        exam_type = request.form['exam_type']
        max_marks = request.form['max_marks']
        sheet_pattern = request.form.get('sheet_pattern', 'standard_8q')
        
        try:
            conn = sqlite3.connect(app.config["DB_PATH"])
            c = conn.cursor()
            c.execute('''INSERT INTO subjects (subject_name, subject_code, exam_type, max_marks, sheet_pattern, created_by)
                         VALUES (?, ?, ?, ?, ?, ?)''',
                      (subject_name, subject_code, exam_type, max_marks, sheet_pattern, session['user_id']))
            conn.commit()
            conn.close()
            flash('Subject added successfully!', 'success')
            return redirect(url_for('subjects'))
        except sqlite3.IntegrityError:
            flash('Subject code already exists', 'error')
    
    return render_template('add_subject.html')

@app.route('/upload_sheet', methods=['GET', 'POST'])
@login_required
def upload_sheet():
    if request.method == 'POST':
        subject_id = request.form['subject_id']
        
        if 'sheet_images' not in request.files:
            flash('No files selected', 'error')
            return redirect(url_for('upload_sheet'))
        
        files = request.files.getlist('sheet_images')
        
        if not files or files[0].filename == '':
            flash('No files selected', 'error')
            return redirect(url_for('upload_sheet'))
        
        if len(files) > 10:
            flash('Maximum 10 files allowed at once', 'error')
            return redirect(url_for('upload_sheet'))
        
        processed_sheets = []
        errors = []

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
             flash("Error: OpenAI API Key not found. Please check your Environment Variables.", "error")
             return redirect(url_for('dashboard'))

        ocr = MarksheetOCR(api_key=api_key)
        
        for file in files:
            if file and allowed_file(file.filename):
                filename = secure_filename(f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{file.filename}")
                filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                file.save(filepath)
                
                try:
                    extracted_data = ocr.extract_marksheet_data(filepath)
                    
                    if 'error' in extracted_data:
                        errors.append(f"{file.filename}: {extracted_data['error']}")
                        continue
                    
                    roll_number = None
                    confidence = 0
                    
                    if extracted_data.get('student'):
                        roll_number = extracted_data['student'].get('roll_number')
                        confidence = extracted_data['student'].get('roll_number_confidence', 0)
                    
                    if confidence < 50:
                        errors.append(f"{file.filename}: Roll number unclear (Confidence: {confidence}%).")
                        if os.path.exists(filepath):
                            os.remove(filepath)
                        continue
                    
                    if not roll_number:
                        errors.append(f"{file.filename}: Could not extract roll number")
                        continue
                    
                    processed_sheets.append({
                        'data': extracted_data,
                        'filename': filename,
                        'roll_number': roll_number,
                        'confidence': confidence,
                        'original_filename': file.filename
                    })
                    
                except Exception as e:
                    errors.append(f"{file.filename}: {str(e)}")
            else:
                errors.append(f"{file.filename}: Invalid file format")
        
        if errors:
            for error in errors:
                flash(error, 'warning')
        
        if not processed_sheets:
            flash('No sheets were successfully processed. Please check image quality.', 'error')
            return redirect(url_for('upload_sheet'))
        
        for sheet in processed_sheets:
            if sheet['confidence'] < 70:
                flash(f"Warning: Roll number '{sheet['roll_number']}' confidence {sheet['confidence']}%. Verify manually.", 'warning')
        
        if len(processed_sheets) == 1:
            sheet = processed_sheets[0]
            return render_template('process_sheet.html', 
                                 data=sheet['data'], 
                                 subject_id=subject_id, 
                                 roll_number=sheet['roll_number'],
                                 confidence=sheet['confidence'],
                                 image_filename=sheet['filename'])
        
        return render_template('process_batch_sheets.html',
                             sheets=processed_sheets,
                             subject_id=subject_id)
    
    else:
        conn = sqlite3.connect(app.config["DB_PATH"])
        c = conn.cursor()
        c.execute("SELECT * FROM subjects ORDER BY subject_name")
        subjects = c.fetchall()
        conn.close()
        return render_template('upload_sheet.html', subjects=subjects)

@app.route('/save_processed_sheet', methods=['POST'])
@login_required
def save_processed_sheet():
    subject_id = request.form.get('subject_id')
    roll_number = request.form.get('roll_number')
    image_filename = request.form.get('image_filename')
    student_name = request.form.get('student_name', 'N/A')
    
    marks = {}
    total_marks = 0.0
    
    for key in request.form:
        if key.startswith('mark_'):
            mark_key = key[5:]
            mark_value = request.form.get(key)
            if mark_value and mark_value.strip():
                try:
                    value = float(mark_value)
                    marks[mark_key] = value
                    total_marks += value
                except ValueError:
                    pass
    
    conn = get_db_connection() 
    c = conn.cursor()
    c.execute('''INSERT INTO answer_sheets 
                 (teacher_id, subject_id, roll_number, sheet_image, extracted_marks, total_marks, processed_at, student_name)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
              (session['user_id'], subject_id, roll_number, image_filename, 
               json.dumps(marks), total_marks, datetime.now(), student_name))
    conn.commit()
    conn.close()
    
    flash('Answer sheet processed and saved successfully!', 'success')
    return redirect(url_for('view_sheets'))

@app.route('/save_batch_sheets', methods=['POST'])
@login_required
def save_batch_sheets():
    subject_id = request.form.get('subject_id')
    sheets_data = request.form.get('sheets_data')
    
    if not sheets_data:
        flash('No data to save', 'error')
        return redirect(url_for('upload_sheet'))
    
    try:
        sheets = json.loads(sheets_data)
        conn = sqlite3.connect(app.config["DB_PATH"])
        c = conn.cursor()
        
        for sheet in sheets:
            c.execute('''INSERT INTO answer_sheets 
                         (teacher_id, subject_id, roll_number, sheet_image, extracted_marks, total_marks, processed_at, student_name)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                      (session['user_id'], subject_id, sheet['roll_number'], sheet['filename'],
                       json.dumps(sheet['marks']), sheet['total'], datetime.now(), sheet.get('student_name', 'N/A')))
        
        conn.commit()
        conn.close()
        
        flash(f'{len(sheets)} answer sheets processed and saved successfully!', 'success')
        return redirect(url_for('view_sheets'))
    
    except Exception as e:
        flash(f'Error saving sheets: {str(e)}', 'error')
        return redirect(url_for('upload_sheet'))

@app.route('/update_sheet_marks', methods=['POST'])
@login_required
def update_sheet_marks():
    sheet_id = request.form.get('sheet_id')
    
    if not sheet_id:
        flash('Invalid sheet ID', 'error')
        return redirect(url_for('view_sheets'))
    
    marks = {}
    total_marks = 0.0
    
    for key in request.form:
        if key.startswith('mark_'):
            mark_key = key[5:]
            mark_value = request.form.get(key)
            if mark_value and mark_value.strip():
                try:
                    value = float(mark_value)
                    marks[mark_key] = value
                    total_marks += value
                except ValueError:
                    pass
    
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    
    if session.get('role') != 'admin':
        c.execute("SELECT teacher_id FROM answer_sheets WHERE id=?", (sheet_id,))
        result = c.fetchone()
        if not result or result[0] != session['user_id']:
            flash('Unauthorized access', 'error')
            conn.close()
            return redirect(url_for('view_sheets'))
    
    c.execute('''UPDATE answer_sheets 
                 SET extracted_marks=?, total_marks=?, processed_at=?
                 WHERE id=?''',
              (json.dumps(marks), total_marks, datetime.now(), sheet_id))
    conn.commit()
    conn.close()
    
    flash('Marks updated successfully!', 'success')
    return redirect(url_for('view_sheets'))

@app.route('/view_sheets')
@login_required
def view_sheets():
    conn = get_db_connection() 
    c = conn.cursor()
    
    if session.get('role') == 'admin':
        c.execute("""
            SELECT a.*, s.subject_name, u.full_name 
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            JOIN users u ON a.teacher_id = u.id
            ORDER BY a.uploaded_at DESC
        """)
    else:
        c.execute("""
            SELECT a.*, s.subject_name 
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            WHERE a.teacher_id = ?
            ORDER BY a.uploaded_at DESC
        """, (session['user_id'],))
    
    sheets = c.fetchall()
    conn.close()
    return render_template('view_sheets.html', sheets=sheets)

# --- EXPORT ROUTES ---
@app.route('/export_all_sheets')
@login_required
def export_all_sheets():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    
    if session.get('role') == 'admin':
        c.execute("""
            SELECT a.roll_number, a.student_name, s.subject_name, s.subject_code, 
                   a.extracted_marks, a.total_marks, a.uploaded_at, u.full_name as teacher_name
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            JOIN users u ON a.teacher_id = u.id
            ORDER BY a.uploaded_at DESC
        """)
    else:
        c.execute("""
            SELECT a.roll_number, a.student_name, s.subject_name, s.subject_code, 
                   a.extracted_marks, a.total_marks, a.uploaded_at
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            WHERE a.teacher_id = ?
            ORDER BY a.uploaded_at DESC
        """, (session['user_id'],))
    
    sheets = c.fetchall()
    conn.close()
    
    if not sheets:
        flash('No sheets to export', 'warning')
        return redirect(url_for('view_sheets'))
    
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Detailed Answer Sheets"
    
    header_fill = PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    
    main_headers = ['Roll Number', 'Student Name', 'Subject', 'Subject Code']
    for q in range(1, 9):
        main_headers.extend([f'Q{q}-A', f'Q{q}-B', f'Q{q}-C', f'Q{q}-D', f'Q{q}-E'])
    
    main_headers.extend(['Total Marks', 'Date'])
    if session.get('role') == 'admin':
        main_headers.append('Teacher')
    
    for col, header in enumerate(main_headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    
    for row_idx, sheet in enumerate(sheets, 2):
        roll_number = sheet[0]
        student_name = sheet[1]
        subject_name = sheet[2]
        subject_code = sheet[3]
        extracted_marks = sheet[4]
        total_marks = sheet[5]
        uploaded_at = sheet[6]
        teacher_name = sheet[7] if session.get('role') == 'admin' else None
        
        marks_dict = json.loads(extracted_marks) if extracted_marks else {}
        questions = {}
        for key, value in marks_dict.items():
            match = re.match(r'question_(\d+)_([A-E])', key)
            if match:
                q_num = int(match.group(1))
                part = match.group(2)
                if q_num not in questions:
                    questions[q_num] = {}
                questions[q_num][part] = value
        
        col_idx = 1
        ws.cell(row=row_idx, column=col_idx, value=roll_number).alignment = Alignment(horizontal='center')
        col_idx += 1
        ws.cell(row=row_idx, column=col_idx, value=student_name).alignment = Alignment(horizontal='center')
        col_idx += 1
        ws.cell(row=row_idx, column=col_idx, value=subject_name).alignment = Alignment(horizontal='center')
        col_idx += 1
        ws.cell(row=row_idx, column=col_idx, value=subject_code).alignment = Alignment(horizontal='center')
        col_idx += 1
        
        for q_num in range(1, 9):
            for part in ['A', 'B', 'C', 'D', 'E']:
                val = questions.get(q_num, {}).get(part, '-')
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                cell.alignment = Alignment(horizontal='center')
                if val != '-':
                    cell.fill = PatternFill(start_color="E7E6E6", end_color="E7E6E6", fill_type="solid")
                col_idx += 1
        
        ws.cell(row=row_idx, column=col_idx, value=total_marks).alignment = Alignment(horizontal='center')
        ws.cell(row=row_idx, column=col_idx).font = Font(bold=True)
        col_idx += 1
        
        date_val = uploaded_at[:10] if uploaded_at else ''
        ws.cell(row=row_idx, column=col_idx, value=date_val).alignment = Alignment(horizontal='center')
        col_idx += 1
        
        if session.get('role') == 'admin':
            ws.cell(row=row_idx, column=col_idx, value=teacher_name).alignment = Alignment(horizontal='center')
    
    ws.freeze_panes = 'A2'
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    
    return send_file(
        output,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f'detailed_answer_sheets_{datetime.now().strftime("%Y%m%d_%H%M%S")}.xlsx'
    )

@app.route('/export_all_sheets_pdf')
@login_required
def export_all_sheets_pdf():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    
    if session.get('role') == 'admin':
        c.execute("""
            SELECT a.roll_number, a.student_name, s.subject_name, s.subject_code,
                   a.extracted_marks, a.total_marks, a.uploaded_at, u.full_name as teacher_name
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            JOIN users u ON a.teacher_id = u.id
            ORDER BY a.uploaded_at DESC
        """)
    else:
        c.execute("""
            SELECT a.roll_number, a.student_name, s.subject_name, s.subject_code,
                   a.extracted_marks, a.total_marks, a.uploaded_at
            FROM answer_sheets a
            JOIN subjects s ON a.subject_id = s.id
            WHERE a.teacher_id = ?
            ORDER BY a.uploaded_at DESC
        """, (session['user_id'],))
    
    sheets = c.fetchall()
    conn.close()
    
    if not sheets:
        flash('No sheets to export', 'warning')
        return redirect(url_for('view_sheets'))
    
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A3), topMargin=0.5*inch, bottomMargin=0.5*inch)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('CustomTitle', parent=styles['Heading1'], fontSize=18, textColor=colors.HexColor('#4F81BD'), alignment=1)
    elements.append(Paragraph("Detailed Answer Sheets Report", title_style))
    elements.append(Spacer(1, 0.2*inch))
    
    for idx, sheet in enumerate(sheets, 1):
        roll_number = sheet[0]
        student_name = sheet[1]
        subject_name = sheet[2]
        subject_code = sheet[3]
        extracted_marks = sheet[4]
        total_marks = sheet[5]
        uploaded_at = sheet[6]
        teacher_name = sheet[7] if session.get('role') == 'admin' else None
        
        info_style = ParagraphStyle('InfoStyle', parent=styles['Normal'], fontSize=10, spaceAfter=5)
        elements.append(Paragraph(f"<b>Sheet {idx}</b>", info_style))
        
        info_data = [
            ['Roll Number:', roll_number, 'Student:', student_name or 'N/A'],
            ['Subject:', subject_name, 'Code:', subject_code],
        ]
        if session.get('role') == 'admin':
            info_data.append(['Teacher:', teacher_name, 'Date:', str(uploaded_at)[:10]])
        else:
            info_data.append(['Date:', str(uploaded_at)[:10], '', ''])
        
        info_table = Table(info_data, colWidths=[1.5*inch, 2*inch, 1.5*inch, 2*inch])
        info_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('TEXTCOLOR', (0, 0), (0, -1), colors.HexColor('#4F81BD')),
        ]))
        elements.append(info_table)
        elements.append(Spacer(1, 0.1*inch))
        
        marks_dict = json.loads(extracted_marks) if extracted_marks else {}
        questions = {}
        for key, value in marks_dict.items():
            match = re.match(r'question_(\d+)_([A-E])', key)
            if match:
                q_num = int(match.group(1))
                part = match.group(2)
                if q_num not in questions:
                    questions[q_num] = {}
                questions[q_num][part] = value
        
        marks_data = [['Question', 'Part A', 'Part B', 'Part C', 'Part D', 'Part E', 'Q Total']]
        
        for q_num in range(1, 9):
            row = [f'Q{q_num}']
            q_total = 0
            for part in ['A', 'B', 'C', 'D', 'E']:
                val = questions.get(q_num, {}).get(part)
                if val is not None:
                    row.append(str(val))
                    q_total += float(val)
                else:
                    row.append('-')
            row.append(str(q_total) if q_total > 0 else '-')
            marks_data.append(row)
        
        marks_data.append(['', '', '', 'TOTAL MARKS:', '', '', str(total_marks)])
        
        marks_table = Table(marks_data, colWidths=[0.8*inch, 0.7*inch, 0.7*inch, 0.7*inch, 0.7*inch, 0.7*inch, 0.9*inch])
        marks_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4F81BD')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('BACKGROUND', (0, 1), (-1, -2), colors.beige),
            ('GRID', (0, 0), (-1, -2), 0.5, colors.grey),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#D9D9D9')),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ]))
        
        elements.append(marks_table)
        elements.append(Spacer(1, 0.3*inch))
        
        if idx % 2 == 0 and idx < len(sheets):
            elements.append(PageBreak())
    
    doc.build(elements)
    buffer.seek(0)
    return send_file(
        buffer,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=f'detailed_answer_sheets_{datetime.now().strftime("%Y%m%d_%H%M%S")}.pdf'
    )

@app.route('/admin/users')
@login_required
@admin_required
def admin_users():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE role='teacher' ORDER BY created_at DESC")
    users = c.fetchall()
    conn.close()
    return render_template('admin_users.html', users=users)

@app.route('/admin/approve_user/<int:user_id>')
@login_required
@admin_required
def approve_user(user_id):
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("UPDATE users SET status='approved' WHERE id=?", (user_id,))
    conn.commit()
    conn.close()
    flash('User approved successfully!', 'success')
    return redirect(url_for('admin_users'))

@app.route('/admin/reject_user/<int:user_id>')
@login_required
@admin_required
def reject_user(user_id):
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("UPDATE users SET status='rejected' WHERE id=?", (user_id,))
    conn.commit()
    conn.close()
    flash('User rejected', 'info')
    return redirect(url_for('admin_users'))

# --- HELPER FUNCTIONS FOR SCANNING ---
def calculate_image_hash(image):
    small = cv2.resize(image, (8, 8), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    avg = gray.mean()
    hash_str = ''.join(['1' if pixel > avg else '0' for pixel in gray.flatten()])
    return hash_str

def is_duplicate_document(image_hash):
    current_time = time.time()
    expired_hashes = [h for h, t in processed_hashes.items() if current_time - t > HASH_EXPIRY]
    for h in expired_hashes:
        del processed_hashes[h]
    
    if image_hash in processed_hashes:
        return True
    
    for existing_hash in processed_hashes.keys():
        similarity = sum(a == b for a, b in zip(image_hash, existing_hash)) / len(image_hash)
        if similarity > 0.90:
            return True
    return False

def process_document_background(image_data, subject_id, user_id):
    global last_processed_time
    try:
        nparr = np.frombuffer(image_data, np.uint8)
        image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"auto_scan_{timestamp}.jpg"
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        cv2.imwrite(filepath, image)
        
        load_dotenv()
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            print("❌ Error: OpenAI API Key not found in background thread.")
            return False
        
        ocr = MarksheetOCR(api_key=api_key)
        extracted_data = ocr.extract_marksheet_data(filepath)
        
        if 'error' not in extracted_data:
            roll_number = extracted_data.get('student', {}).get('roll_number')
            confidence = extracted_data.get('student', {}).get('roll_number_confidence', 0)
            student_name = extracted_data.get('student', {}).get('name', 'N/A')
            
            if confidence >= 60 and roll_number:
                marks = {}
                total_marks = 0.0
                
                if extracted_data.get('marks'):
                    for q_num in range(1, 9):
                        q_key = f'question_{q_num}'
                        if q_key in extracted_data['marks']:
                            for part in ['A', 'B', 'C', 'D', 'E']:
                                if part in extracted_data['marks'][q_key]:
                                    val = extracted_data['marks'][q_key][part]
                                    if val is not None:
                                        marks[f'question_{q_num}_{part}'] = float(val)
                                        total_marks += float(val)
                
                conn = sqlite3.connect(app.config["DB_PATH"])
                c = conn.cursor()
                c.execute('''INSERT INTO answer_sheets 
                             (teacher_id, subject_id, roll_number, sheet_image, extracted_marks, total_marks, processed_at, student_name)
                             VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                          (user_id, subject_id, roll_number, filename, 
                           json.dumps(marks), total_marks, datetime.now(), student_name))
                conn.commit()
                conn.close()
                print(f"✅ Successfully processed: {roll_number} - {total_marks} marks")
                return True
            else:
                print(f"❌ Low confidence: {confidence}% - {roll_number}")
                if os.path.exists(filepath):
                    os.remove(filepath)
                return False
        else:
            print(f"❌ OCR Error: {extracted_data['error']}")
            return False
            
    except Exception as e:
        print(f"❌ Background processing error: {str(e)}")
        return False
    finally:
        last_processed_time = time.time()

@app.route('/smart_scan')
@login_required
def smart_scan():
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("SELECT * FROM subjects ORDER BY subject_name")
    subjects = c.fetchall()
    conn.close()
    return render_template('smart_scan.html', subjects=subjects)

@app.route('/capture_document', methods=['POST'])
@login_required
def capture_document():
    global last_processed_time
    try:
        current_time = time.time()
        time_since_last = current_time - last_processed_time
        
        if time_since_last < PROCESSING_COOLDOWN:
            return jsonify({
                'success': False,
                'error': 'cooldown',
                'wait_time': int(PROCESSING_COOLDOWN - time_since_last),
                'message': f'Please wait {int(PROCESSING_COOLDOWN - time_since_last)} seconds'
            })
        
        data = request.get_json()
        image_data_url = data.get('image')
        subject_id = data.get('subject_id')
        
        if not image_data_url or not subject_id:
            return jsonify({'success': False, 'error': 'Missing data'})
        
        try:
            image_data = image_data_url.split(',')[1]
            image_bytes = base64.b64decode(image_data)
            nparr = np.frombuffer(image_bytes, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        except Exception as e:
            return jsonify({'success': False, 'error': f'Invalid image data: {str(e)}'})
        
        image_hash = calculate_image_hash(image)
        if is_duplicate_document(image_hash):
            return jsonify({
                'success': False,
                'error': 'duplicate',
                'message': 'Document already captured recently.'
            })
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"manual_capture_{timestamp}.jpg"
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        cv2.imwrite(filepath, image)
        
        processed_hashes[image_hash] = current_time
        
        # Start background processing
        thread = threading.Thread(
            target=process_document_background,
            args=(image_bytes, subject_id, session['user_id'])
        )
        thread.daemon = True
        thread.start()
        
        last_processed_time = current_time
        
        return jsonify({
            'success': True,
            'message': 'Image captured! Processing in background...',
            'filename': filename
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/scan_status')
@login_required
def scan_status():
    current_time = time.time()
    time_since_last = current_time - last_processed_time
    can_process = time_since_last >= PROCESSING_COOLDOWN
    
    conn = sqlite3.connect(app.config["DB_PATH"])
    c = conn.cursor()
    c.execute("""
        SELECT roll_number, student_name, total_marks, processed_at 
        FROM answer_sheets 
        WHERE teacher_id = ? 
        ORDER BY processed_at DESC 
        LIMIT 5
    """, (session['user_id'],))
    recent_scans = c.fetchall()
    conn.close()
    
    return jsonify({
        'can_process': can_process,
        'cooldown_remaining': int(max(0, PROCESSING_COOLDOWN - time_since_last)),
        'recent_scans': [
            {
                'roll_number': s[0],
                'student_name': s[1],
                'total_marks': s[2],
                'time': s[3]
            } for s in recent_scans
        ]
    })

if __name__ == '__main__':
    # DO NOT call init_db() here. It is called globally above.
    app.run(debug=False)

#new