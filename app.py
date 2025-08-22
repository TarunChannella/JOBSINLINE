from flask import Flask, request, jsonify, render_template
from flask_cors import CORS
from pymongo import MongoClient
from flask_bcrypt import Bcrypt
import os
import PyPDF2
import requests
import re
import logging

# Configure logging to capture server-side errors
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

app = Flask(__name__, static_folder='static', template_folder='templates')
CORS(app)
bcrypt = Bcrypt(app)

# MongoDB setup
MONGO_URI = os.environ.get('MONGO_URI', 'mongodb://localhost:27017/')
client = MongoClient(MONGO_URI)
db = client['jobsinline']
users_collection = db['users']
job_roles_collection = db['job_roles_data'] # This collection is populated by the migration script

# Google Generative AI API setup - Using your provided API key
GOOGLE_API_KEY = "REDACTED_GOOGLE_API_KEY"  # Using your API key
GOOGLE_API_URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key=' + GOOGLE_API_KEY

# Fallback job data for common roles when AI service is unavailable
FALLBACK_JOB_DATA = {
    "android developer": {
        "skills": "Java, Kotlin, Android SDK, XML, SQLite",
        "frameworks": "Android Jetpack, Retrofit, Dagger"
    },
    "web developer": {
        "skills": "HTML, CSS, JavaScript, Python, SQL",
        "frameworks": "React, Angular, Django, Flask"
    },
    "data scientist": {
        "skills": "Python, R, SQL, Statistics, Machine Learning",
        "frameworks": "TensorFlow, PyTorch, Scikit-learn, Pandas"
    },
    "frontend developer": {
        "skills": "HTML, CSS, JavaScript, TypeScript",
        "frameworks": "React, Angular, Vue.js, Bootstrap"
    },
    "backend developer": {
        "skills": "Python, Java, Node.js, SQL, NoSQL",
        "frameworks": "Django, Flask, Spring Boot, Express.js"
    },
    "full stack developer": {
        "skills": "HTML, CSS, JavaScript, Python, SQL",
        "frameworks": "React, Django, Node.js, MongoDB"
    }
}

def standardize_job_name(job_name):
    """Standardize job names for better matching"""
    # Convert to lowercase and remove special characters
    standardized = re.sub(r'[^\w\s]', '', job_name.lower().strip())
    # Remove common suffixes/prefixes
    standardized = re.sub(r'\b(senior|junior|lead|principal)\b', '', standardized)
    standardized = re.sub(r'\b(i|ii|iii|iv)\b', '', standardized)
    # Remove extra spaces
    standardized = re.sub(r'\s+', ' ', standardized).strip()
    return standardized

def find_job_in_database(job_role):
    """Find a job role in the database with flexible matching"""
    # Standardize the input job role
    standardized_input = standardize_job_name(job_role)
    
    # Try exact match first
    job_data = job_roles_collection.find_one({'standardized_job_role': standardized_input})
    if job_data:
        return job_data
    
    # Try partial match if exact match fails
    # Split into words and try to match any combination
    words = standardized_input.split()
    if len(words) > 1:
        # Try matching with the first word removed
        for i in range(len(words)):
            partial = ' '.join(words[:i] + words[i+1:])
            job_data = job_roles_collection.find_one({'standardized_job_role': partial})
            if job_data:
                return job_data
    
    # Try matching individual words
    for word in words:
        if len(word) > 3:  # Only match words longer than 3 characters
            job_data = job_roles_collection.find_one({
                'standardized_job_role': {'$regex': word, '$options': 'i'}
            })
            if job_data:
                return job_data
    
    return None

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/main.html')
def main_page():
    return render_template('main.html')

@app.route('/auth', methods=['POST'])
def auth():
    req = request.get_json()
    action = req.get('action')
    username = req.get('username')
    password = req.get('password')

    if action == 'login':
        user = users_collection.find_one({'Username': username})
        if not user:
            return jsonify({'success': False, 'message': 'No username found! Please register.', 'redirect': 'register'}), 404
        if not bcrypt.check_password_hash(user['Password'], password):
            return jsonify({'success': False, 'message': 'Incorrect password!'}), 401
        return jsonify({'success': True, 'message': 'Login successful!', 'redirect': 'main', 'username': username})
    
    elif action == 'register':
        email = req.get('email')
        phone = req.get('phone')

        if users_collection.find_one({'Username': username}):
            return jsonify({'success': False, 'message': 'Username already exists!'}), 400

        hashed_password = bcrypt.generate_password_hash(password).decode('utf-8')
        users_collection.insert_one({'Username': username, 'Email': email, 'Phone': phone, 'Password': hashed_password})
        return jsonify({'success': True, 'message': 'Registration successful! You can now log in.'}), 201
    
    else:
        return jsonify({'success': False, 'message': 'Invalid action'}), 400

def perform_analysis(resume_text, required_skills_str, required_frameworks_str):
    required_skills = [s.strip() for s in (required_skills_str or '').split(',') if s.strip()]
    required_frameworks = [f.strip() for f in (required_frameworks_str or '').split(',') if f.strip()]

    skills_found = [s for s in required_skills if s.lower() in resume_text.lower()]
    frameworks_found = [f for f in required_frameworks if f.lower() in resume_text.lower()]

    additional_skills = [s for s in required_skills if s not in skills_found]
    additional_frameworks = [f for f in required_frameworks if f not in frameworks_found]

    skills_prob = (len(skills_found) / len(required_skills) * 50) if required_skills else 0
    frameworks_prob = (len(frameworks_found) / len(required_frameworks) * 50) if required_frameworks else 0
    probability = round(skills_prob + frameworks_prob)

    if probability == 100:
        feedback = 'Great job! You are a perfect match for this role!'
    elif probability >= 50:
        feedback = f'You have some required skills. To improve, focus on: {", ".join(additional_skills + additional_frameworks)}'
    else:
        feedback = f'Significant improvement needed. You should learn: {", ".join(additional_skills + additional_frameworks)}'

    return {
        'probability': probability,
        'additionalSkills': ', '.join(additional_skills) or 'None',
        'additionalFrameworks': ', '.join(additional_frameworks) or 'None',
        'feedback': feedback,
    }

def get_job_requirements_from_ai(job_role):
    """Get job requirements from AI service with fallback"""
    prompt = f"Provide the basic programming languages (skills) and frameworks required for the job role '{job_role}'. Respond in this format: - Skills: skill1, skill2 - Frameworks: framework1, framework2"
    
    try:
        result = requests.post(GOOGLE_API_URL, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=10)
        
        # Log the response for debugging
        logging.info(f"AI API response status: {result.status_code}")
        logging.info(f"AI API response content: {result.text[:500]}...")  # Log first 500 chars
        
        if result.status_code != 200:
            logging.error(f"AI service returned status code: {result.status_code}")
            logging.error(f"Response: {result.text}")
            return get_fallback_job_requirements(job_role)
            
        response_data = result.json()
        
        if 'candidates' not in response_data or not response_data['candidates']:
            logging.error("AI service returned invalid response format")
            return get_fallback_job_requirements(job_role)
            
        response_text = response_data['candidates'][0]['content']['parts'][0]['text']
        
        skills_match = re.search(r'Skills: (.+)', response_text, re.I)
        frameworks_match = re.search(r'Frameworks: (.+)', response_text, re.I)
        
        required_skills = skills_match.group(1) if skills_match else ''
        required_frameworks = frameworks_match.group(1) if frameworks_match else ''
        
        return required_skills, required_frameworks
        
    except requests.exceptions.RequestException as e:
        logging.error(f"Error calling AI service: {e}")
        return get_fallback_job_requirements(job_role)
    except Exception as e:
        logging.error(f"Unexpected error processing AI response: {e}")
        return get_fallback_job_requirements(job_role)

def get_fallback_job_requirements(job_role):
    """Get fallback job requirements for common roles"""
    job_role_lower = job_role.lower()
    
    # Check if we have fallback data for this role
    for role, data in FALLBACK_JOB_DATA.items():
        if role in job_role_lower:
            return data["skills"], data["frameworks"]
    
    # Generic fallback for unknown roles
    return "Programming, Problem Solving, Communication", "Industry-specific frameworks"

@app.route('/upload', methods=['POST'])
def upload():
    if 'resume' not in request.files or 'jobRole' not in request.form:
        return jsonify({'success': False, 'error': 'No file or job role provided'}), 400

    file = request.files['resume']
    job_role = request.form['jobRole']
    
    # Check if file is a PDF
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No selected file'}), 400
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'error': 'Only PDF files are allowed'}), 400
    
    file_path = os.path.join('uploads', file.filename)
    os.makedirs('uploads', exist_ok=True)
    file.save(file_path)

    try:
        with open(file_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            resume_text = ''
            for page in reader.pages:
                resume_text += page.extract_text() or ''

        # Use improved job matching
        job_data = find_job_in_database(job_role)

        if job_data:
            logging.info(f"Found job in database: {job_data['JOB ROLES']}")
            analysis_result = perform_analysis(
                resume_text,
                job_data.get('PROGRAMMING SKILLS'),
                job_data.get('FRAMEWORKS')
            )
            response = {
                'success': True,
                'jobRole': job_role,
                'probability': analysis_result['probability'],
                'additionalSkills': analysis_result['additionalSkills'],
                'additionalFrameworks': analysis_result['additionalFrameworks'],
                'feedback': analysis_result['feedback']
            }
        else:
            logging.info(f"Job not found in database: {job_role}. Using AI/fallback.")
            # Get job requirements from AI or fallback
            required_skills, required_frameworks = get_job_requirements_from_ai(job_role)
            
            analysis_result = perform_analysis(
                resume_text,
                required_skills,
                required_frameworks
            )

            # Save to database even if we used fallback data
            standardized_job = standardize_job_name(job_role)
            job_roles_collection.insert_one({
                'JOB ROLES': job_role,
                'standardized_job_role': standardized_job,
                'PROGRAMMING SKILLS': required_skills,
                'FRAMEWORKS': required_frameworks
            })

            response = {
                'success': True,
                'jobRole': job_role,
                'probability': analysis_result['probability'],
                'additionalSkills': analysis_result['additionalSkills'],
                'additionalFrameworks': analysis_result['additionalFrameworks'],
                'feedback': analysis_result['feedback']
            }

    except Exception as e:
        logging.error(f"Error processing resume analysis: {e}", exc_info=True)
        return jsonify({'success': False, 'error': 'An error occurred during analysis.', 'details': str(e)}), 500
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

    return jsonify(response)

@app.route('/related_jobs', methods=['POST'])
def related_jobs():
    if 'resume' not in request.files:
        return jsonify({'success': False, 'error': 'No resume file provided'}), 400

    file = request.files['resume']
    
    # Check if file is a PDF
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No selected file'}), 400
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'error': 'Only PDF files are allowed'}), 400
    
    file_path = os.path.join('uploads', file.filename)
    os.makedirs('uploads', exist_ok=True)
    file.save(file_path)
    
    resume_text = ""
    try:
        # Extract text from PDF
        with open(file_path, 'rb') as f:
            try:
                reader = PyPDF2.PdfReader(f)
                for page_num, page in enumerate(reader.pages):
                    try:
                        page_text = page.extract_text()
                        if page_text:
                            resume_text += page_text + "\n"
                    except Exception as e:
                        logging.error(f"Error extracting text from page {page_num}: {e}")
                        continue
                
                if not resume_text.strip():
                    return jsonify({'success': False, 'error': 'Could not extract text from PDF. The file might be corrupted or scanned.'}), 400
                    
            except Exception as e:
                logging.error(f"Error reading PDF: {e}")
                return jsonify({'success': False, 'error': 'Error reading PDF file. Please try a different file.'}), 400

        # Check if MongoDB connection is working
        try:
            job_roles_count = job_roles_collection.count_documents({})
            logging.info(f"Found {job_roles_count} job roles in database")
            
            if job_roles_count == 0:
                logging.warning("No job roles found in database")
                return jsonify({'success': False, 'error': 'No job roles available in the database. Please contact administrator.'}), 500
                
        except Exception as e:
            logging.error(f"Error connecting to MongoDB: {e}")
            return jsonify({'success': False, 'error': 'Database connection error. Please try again later.'}), 500

        # Get all job roles
        try:
            job_roles = list(job_roles_collection.find({}))
            logging.info(f"Retrieved {len(job_roles)} job roles from database")
        except Exception as e:
            logging.error(f"Error retrieving job roles: {e}")
            return jsonify({'success': False, 'error': 'Error retrieving job roles from database.'}), 500

        related_jobs_list = []
        failed_jobs = 0

        for job_data in job_roles:
            try:
                job_title = job_data.get('JOB ROLES', 'Unknown Job')
                skills = job_data.get('PROGRAMMING SKILLS', '')
                frameworks = job_data.get('FRAMEWORKS', '')
                
                # Skip if no job title
                if not job_title or job_title == 'Unknown Job':
                    logging.warning(f"Skipping job with missing title: {job_data}")
                    continue
                    
                analysis = perform_analysis(resume_text, skills, frameworks)
                
                related_jobs_list.append({
                    'jobRole': job_title,
                    'probability': analysis['probability'],
                    'additionalSkills': analysis['additionalSkills'],
                    'additionalFrameworks': analysis['additionalFrameworks']
                })
                
            except Exception as e:
                failed_jobs += 1
                job_title = job_data.get('JOB ROLES', 'Unknown Job') if job_data else 'Unknown Job'
                logging.error(f"Error analyzing job '{job_title}': {e}")
                continue

        if failed_jobs > 0:
            logging.warning(f"Failed to analyze {failed_jobs} out of {len(job_roles)} jobs")

        if not related_jobs_list:
            logging.warning("No jobs could be analyzed successfully")
            return jsonify({'success': False, 'error': 'Could not analyze any jobs. Please try again or contact support.'}), 500

        # Sort by probability
        related_jobs_list.sort(key=lambda x: x['probability'], reverse=True)
        
        # Log top matches for debugging
        top_matches = related_jobs_list[:3]
        for job in top_matches:
            logging.info(f"Top match: {job['jobRole']} with {job['probability']}% probability")

        return jsonify({'success': True, 'relatedJobs': related_jobs_list})

    except Exception as e:
        logging.error(f"Unexpected error in related_jobs: {e}", exc_info=True)
        return jsonify({'success': False, 'error': 'An unexpected error occurred while finding related jobs.', 'details': str(e)}), 500
    finally:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception as e:
                logging.error(f"Error removing file {file_path}: {e}")

@app.route('/chatbot', methods=['POST'])
def chatbot():
    req = request.get_json()
    message = req.get('message')
    if not message:
        return jsonify({'success': False, 'error': 'No message provided'}), 400
    
    try:
        prompt = (
            f"Respond to the following user query in a short, clear, and well-punctuated way. "
            f"Fix any spacing or punctuation issues.\nUser: {message}\nBot:"
        )
        result = requests.post(GOOGLE_API_URL, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=10)
        
        # Log the response for debugging
        logging.info(f"Chatbot AI API response status: {result.status_code}")
        
        if result.status_code != 200:
            logging.error(f"Chatbot AI service returned status code: {result.status_code}")
            logging.error(f"Response: {result.text}")
            return jsonify({
                'success': True, 
                'response': "I'm having trouble connecting to my AI service right now. Please try again later."
            })
            
        response_text = result.json()['candidates'][0]['content']['parts'][0]['text']
        response_text = re.sub(r'\s+', ' ', response_text).strip()
        response_text = re.sub(r'\s+([.,!?;:])', r'\1', response_text)
        sentence_end = response_text.find('.')
        if sentence_end != -1:
            short_resp = response_text[:sentence_end+1]
        else:
            short_resp = response_text[:100]
        return jsonify({'success': True, 'response': short_resp.strip()})
    except Exception as e:
        logging.error(f"Error processing chatbot request: {e}", exc_info=True)
        return jsonify({'success': False, 'error': 'Error processing chatbot request', 'details': str(e)}), 500

@app.route('/find_jobs', methods=['POST'])
def find_jobs():
    if 'resume' not in request.files:
        return jsonify({'success': False, 'error': 'No resume file provided'}), 400

    file = request.files['resume']
    
    # Check if file is a PDF
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No selected file'}), 400
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'error': 'Only PDF files are allowed'}), 400
    
    file_path = os.path.join('uploads', file.filename)
    os.makedirs('uploads', exist_ok=True)
    file.save(file_path)

    try:
        with open(file_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            resume_text = ''
            for page in reader.pages:
                resume_text += page.extract_text() or ''

        job_roles = list(job_roles_collection.find())
        jobs_list = []

        for job_data in job_roles:
            analysis = perform_analysis(
                resume_text,
                job_data.get('PROGRAMMING SKILLS'),
                job_data.get('FRAMEWORKS')
            )
            jobs_list.append({
                'jobRole': job_data.get('JOB ROLES'),
                'probability': analysis['probability'],
                'additionalSkills': analysis['additionalSkills'],
                'additionalFrameworks': analysis['additionalFrameworks']
            })

        jobs_list.sort(key=lambda x: x['probability'], reverse=True)

        return jsonify({'success': True, 'jobs': jobs_list})

    except Exception as e:
        logging.error(f"Error finding jobs: {e}", exc_info=True)
        return jsonify({'success': False, 'error': 'An error occurred while finding jobs.', 'details': str(e)}), 500
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

# Debug endpoint to test AI service
@app.route('/debug/ai_test', methods=['GET'])
def debug_ai_test():
    """Debug endpoint to test AI service"""
    try:
        prompt = "Test prompt: Respond with 'AI service is working'"
        result = requests.post(GOOGLE_API_URL, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=10)
        
        return jsonify({
            'success': True,
            'status_code': result.status_code,
            'response': result.text[:500] + "..." if len(result.text) > 500 else result.text
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# Debug endpoint to list job roles
@app.route('/debug/job_roles', methods=['GET'])
def debug_job_roles():
    """Debug endpoint to list all job roles in the database"""
    try:
        job_roles = list(job_roles_collection.find({}, {'JOB ROLES': 1, 'standardized_job_role': 1}))
        return jsonify({
            'success': True,
            'count': len(job_roles),
            'job_roles': job_roles
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# Debug endpoint to test PDF text extraction
@app.route('/debug/test_pdf', methods=['POST'])
def debug_test_pdf():
    """Debug endpoint to test PDF text extraction"""
    if 'resume' not in request.files:
        return jsonify({'success': False, 'error': 'No file provided'}), 400
        
    file = request.files['resume']
    file_path = os.path.join('uploads', file.filename)
    os.makedirs('uploads', exist_ok=True)
    file.save(file_path)
    
    try:
        with open(file_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            text = ""
            for page in reader.pages:
                text += page.extract_text() or ""
                
        return jsonify({
            'success': True,
            'file_name': file.filename,
            'pages': len(reader.pages),
            'text_length': len(text),
            'text_preview': text[:200] + "..." if len(text) > 200 else text
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

# Debug endpoint to test resume analysis
@app.route('/debug/test_analysis', methods=['POST'])
def debug_test_analysis():
    """Debug endpoint to test resume analysis"""
    if 'resume' not in request.files or 'jobRole' not in request.form:
        return jsonify({'success': False, 'error': 'Missing file or job role'}), 400
        
    file = request.files['resume']
    job_role = request.form['jobRole']
    file_path = os.path.join('uploads', file.filename)
    os.makedirs('uploads', exist_ok=True)
    file.save(file_path)
    
    try:
        with open(file_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            resume_text = ""
            for page in reader.pages:
                resume_text += page.extract_text() or ""
                
        # Get job requirements
        job_data = find_job_in_database(job_role)
        
        if job_data:
            skills = job_data.get('PROGRAMMING SKILLS', '')
            frameworks = job_data.get('FRAMEWORKS', '')
        else:
            skills, frameworks = get_fallback_job_requirements(job_role)
            
        analysis = perform_analysis(resume_text, skills, frameworks)
        
        return jsonify({
            'success': True,
            'job_role': job_role,
            'skills': skills,
            'frameworks': frameworks,
            'analysis': analysis
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)