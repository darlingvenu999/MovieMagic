# Movie Magic — Cloud-Based 3D Movie Ticket Booking Web Application

**Movie Magic** is a cloud-native, 3D-animated movie ticket booking web application built with **Python Flask** and **Boto3**, deployed on **Amazon EC2** using **Gunicorn** and **Nginx**. Users can register, log in, search movies by location, genre, or keyword, explore an interactive 3D auditorium seat map, book tickets with atomic DynamoDB seat locking, and receive instant email confirmations via **Amazon SNS**, all secured by an **AWS IAM Role** following least-privilege principles.

---

## 1. Architecture & AWS Services

| Layer | Technology | Role in Movie Magic |
| :--- | :--- | :--- |
| **Frontend** | HTML5, CSS3, JavaScript, Three.js (WebGL) | 3D Theater Intro fly-through, 3D holographic movie cards, 3D tiered auditorium seat selector, 3D collectible ticket stubs |
| **Backend** | Python 3, Flask, Werkzeug | Routing, session auth, PBKDF2 password hashing, atomic booking logic, Boto3 integration (`app.py`) |
| **Database** | Amazon DynamoDB | Stores users (`MovieMagic_Users`), movies & showtime seat maps (`MovieMagic_Movies`), and bookings (`MovieMagic_Bookings`) |
| **Notifications** | Amazon SNS | Sends booking and cancellation e-ticket confirmation emails |
| **Security** | AWS IAM Role (EC2 Instance Profile) | Grants least-privilege DynamoDB & SNS permissions to EC2 with zero hardcoded AWS keys |
| **Hosting** | Amazon EC2 + Gunicorn + Nginx | Production WSGI server behind Nginx reverse proxy |

---

## 2. Project Folder Structure

All HTML templates, embedded CSS, and embedded JavaScript reside inside `templates/`, and all Python backend code lives in `app.py` (no `static/` folder is used).

```text
movie magic/
├── app.py                              # Flask backend & Boto3 AWS integration
├── requirements.txt                    # Python dependencies (Flask, boto3, gunicorn)
├── README.md                           # Complete project & AWS deployment documentation
└── templates/
    ├── base.html                       # Shared 3D WebGL backdrop, navbar, theme & button animations
    ├── index.html                      # 3D Theater Intro fly-through, search/genre filters, 3D movie cards
    ├── movie_detail.html               # Interactive 3D auditorium seat map & live checkout summary
    ├── booking_confirmation.html       # 3D golden ticket flip reveal, confetti & SNS status
    ├── bookings.html                   # 3D collectible ticket stubs & seat cancellation
    ├── login.html                      # 3D glassmorphic VIP sign-in portal
    └── register.html                   # 3D glassmorphic VIP registration & SNS email subscription
```

---

## 3. DynamoDB Database Design & Manual Setup

### Table Overview

| Table Name | Partition Key (PK) | Type | Purpose |
| :--- | :--- | :--- | :--- |
| `MovieMagic_Users` | `email` | String (`S`) | Stores registered user accounts, hashed passwords, and preferred city |
| `MovieMagic_Movies` | `movie_id` | String (`S`) | Stores movie catalog, theater info, showtimes, pricing, and `booked_seats_by_showtime` |
| `MovieMagic_Bookings` | `booking_id` | String (`S`) | Stores ticket reservations, seats, total paid, status (`CONFIRMED` / `CANCELLED`), and timestamps |

> **Optional GSI on `MovieMagic_Bookings`:** `UserEmailIndex` with Partition Key `user_email` (String) and Sort Key `booked_at` (String). If you skip creating the GSI, `app.py` automatically falls back to a filtered scan so your app continues working without errors.

### Step-by-Step: Create Tables Manually in AWS Console

1. Open the **AWS Management Console** and navigate to **DynamoDB** (ensure you select your target region, e.g., `us-east-1`).
2. Click **Create table** for each of the three tables below:

#### Table 1: `MovieMagic_Users`
- **Table name:** `MovieMagic_Users`
- **Partition key:** `email` — Type: **String**
- **Sort key:** *(leave blank)*
- **Table settings:** Default settings (On-demand or Free Tier Provisioned)
- Click **Create table**.

#### Table 2: `MovieMagic_Movies`
- **Table name:** `MovieMagic_Movies`
- **Partition key:** `movie_id` — Type: **String**
- **Sort key:** *(leave blank)*
- **Table settings:** Default settings
- Click **Create table**.
- *(Note: `app.py` automatically seeds 8 rich sample movies into `MovieMagic_Movies` on first load if the table is empty!)*

#### Table 3: `MovieMagic_Bookings`
- **Table name:** `MovieMagic_Bookings`
- **Partition key:** `booking_id` — Type: **String**
- **Sort key:** *(leave blank)*
- **Optional Secondary Index (Recommended):**
  - Under **Table settings**, select **Customize settings** &rarr; **Secondary indexes** &rarr; **Create global index**
  - **Partition key:** `user_email` (String)
  - **Sort key:** `booked_at` (String)
  - **Index name:** `UserEmailIndex`
- Click **Create table**.

### How `app.py` Connects to DynamoDB via Boto3

In `app.py`, Boto3 initializes the DynamoDB resource using the EC2 IAM Role automatically:

```python
dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
users_table = dynamodb.Table("MovieMagic_Users")
movies_table = dynamodb.Table("MovieMagic_Movies")
bookings_table = dynamodb.Table("MovieMagic_Bookings")
```

Seat reservations use a DynamoDB `ConditionExpression` inside `db_reserve_seats()` so two users cannot book the same seat simultaneously.

---

## 4. Amazon SNS Setup (Booking Email Confirmations)

1. Open **Amazon SNS** in the AWS Console.
2. Click **Topics** &rarr; **Create topic**.
3. Choose **Standard** type, enter **Name:** `MovieMagicBookingsTopic`, and click **Create topic**.
4. Copy the **Topic ARN** (e.g., `arn:aws:sns:us-east-1:123456789012:MovieMagicBookingsTopic`) — you will set this as the `SNS_TOPIC_ARN` environment variable.
5. **Email Subscriptions:**
   - When a user registers in Movie Magic, `app.py` calls `sns_client.subscribe(...)` with a `FilterPolicy` on `user_email` so each user only receives their own ticket confirmations.
   - The user receives an AWS confirmation email and must click **Confirm subscription** once to start receiving e-tickets.
   - *(Tip for quick testing: You can also manually create an Email subscription directly on the topic in the AWS Console without a filter policy to receive all booking notifications on your test inbox.)*

---

## 5. AWS IAM Role Setup (Least-Privilege Access)

Never hardcode `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` inside your code or EC2 instance. Instead, create an IAM Role for EC2:

1. Open **IAM** in the AWS Console &rarr; **Policies** &rarr; **Create policy** &rarr; **JSON**.
2. Paste the policy below (replace `<REGION>` and `<ACCOUNT_ID>` with your AWS region and 12-digit Account ID):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "MovieMagicDynamoDBAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:Scan",
        "dynamodb:Query",
        "dynamodb:BatchWriteItem"
      ],
      "Resource": [
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/MovieMagic_Users",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/MovieMagic_Movies",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/MovieMagic_Bookings",
        "arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/MovieMagic_Bookings/index/UserEmailIndex"
      ]
    },
    {
      "Sid": "MovieMagicSNSAccess",
      "Effect": "Allow",
      "Action": [
        "sns:Publish",
        "sns:Subscribe"
      ],
      "Resource": "arn:aws:sns:<REGION>:<ACCOUNT_ID>:MovieMagicBookingsTopic"
    }
  ]
}
```

3. Name the policy `MovieMagicEC2LeastPrivilegePolicy` and click **Create policy**.
4. Go to **IAM** &rarr; **Roles** &rarr; **Create role**:
   - **Trusted entity type:** AWS service
   - **Use case:** EC2
   - Attach `MovieMagicEC2LeastPrivilegePolicy`
   - Name the role `MovieMagicEC2Role` and click **Create role**.
5. Attach `MovieMagicEC2Role` to your EC2 instance (**EC2 Console** &rarr; select instance &rarr; **Actions** &rarr; **Security** &rarr; **Modify IAM role**).

---

## 6. Amazon EC2 Deployment (Gunicorn + Nginx)

### Step 1: Launch EC2 Instance
- **AMI:** Ubuntu Server 24.04 LTS (or Amazon Linux 2023)
- **Instance type:** `t2.micro` or `t3.micro` (Free Tier eligible)
- **Security Group Inbound Rules:**
  - `SSH (22)` from Your IP
  - `HTTP (80)` from `0.0.0.0/0`
  - `HTTPS (443)` from `0.0.0.0/0` (optional if adding SSL)

### Step 2: Install Dependencies & Configure App on EC2 (Ubuntu)

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3-pip python3-venv nginx git

# Place project files in /var/www/movie-magic
cd /var/www/movie-magic
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Step 3: Create Gunicorn Systemd Service

Create `/etc/systemd/system/movie-magic.service`:

```ini
[Unit]
Description=Movie Magic Gunicorn Service
After=network.target

[Service]
User=ubuntu
Group=www-data
WorkingDirectory=/var/www/movie-magic
Environment="PATH=/var/www/movie-magic/venv/bin"
Environment="AWS_REGION=us-east-1"
Environment="SNS_TOPIC_ARN=arn:aws:sns:us-east-1:123456789012:MovieMagicBookingsTopic"
Environment="FLASK_SECRET_KEY=replace-with-a-strong-random-secret"
Environment="FLASK_DEBUG=false"
ExecStart=/var/www/movie-magic/venv/bin/gunicorn --workers 3 --bind unix:movie-magic.sock -m 007 app:app

[Install]
WantedBy=multi-user.target
```

Enable and start Gunicorn:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now movie-magic
sudo systemctl status movie-magic
```

### Step 4: Configure Nginx Reverse Proxy

Create `/etc/nginx/sites-available/movie-magic`:

```nginx
server {
    listen 80;
    server_name _;

    location / {
        include proxy_params;
        proxy_pass http://unix:/var/www/movie-magic/movie-magic.sock;
    }
}
```

Enable the site and restart Nginx:

```bash
sudo ln -s /etc/nginx/sites-available/movie-magic /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl restart nginx
```

---

## 7. Local Testing & End-to-End Verification

### Local UI Preview (No AWS Credentials Required)
You can preview the 3D Theater Intro, 3D seat selector, and booking flow locally using the built-in `LOCAL_DEMO_MODE`:

**Windows PowerShell:**
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:LOCAL_DEMO_MODE = "true"
python app.py
```

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
LOCAL_DEMO_MODE=true python3 app.py
```

Open `http://127.0.0.1:5000` in your browser.

### End-to-End Cloud Test Checklist (on EC2)
1. Visit `http://<EC2_PUBLIC_IP>/health` and confirm `"dynamodb_connected": true` and `"sns_configured": true`.
2. Experience the **3D Theater Intro** on `/` and verify all 8 movies appear (auto-seeded into `MovieMagic_Movies`).
3. Click **Join VIP** (`/register`), create an account, and confirm the **Amazon SNS subscription email** sent to your inbox.
4. Search movies by keyword, filter by **Location** and **Genre**.
5. Open a movie, switch **Showtimes** and **3D Camera Angles** (*3D Stadium*, *Balcony Top*, *Front Immersion*, *Mouse Orbit*), select seats, and click **Confirm & Book Tickets**.
6. Verify:
   - You see the **3D Golden Ticket Reveal** page.
   - A new booking item appears in `MovieMagic_Bookings` in DynamoDB.
   - The booked seats are updated in `MovieMagic_Movies` and appear locked/occupied if you reload the seat map.
   - An **Amazon SNS e-ticket confirmation email** arrives in your inbox.
7. Visit **My 3D Tickets** (`/bookings`) and test **Cancel & Release Seats** to verify seat release and SNS cancellation notification.
