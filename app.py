
import os
import json
import time
import sqlite3
import urllib.request
import urllib.error

from datetime import datetime, timezone
from flask import Flask, render_template, jsonify
from werkzeug.middleware.proxy_fix import ProxyFix
import paramiko

app = Flask(__name__)

# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

VM_HOST = os.getenv("VM_HOST", "192.168.56.101")
VM_USER = os.getenv("VM_USER", "ritamdutta")

VM2_BASE_URL = os.getenv(
    "VM2_BASE_URL",
    "http://192.168.56.102:8080"
)

VM2_RECOVERY_URL = VM2_BASE_URL + "/health"
VM2_ACTIVATE_URL = VM2_BASE_URL + "/activate"

SSH_KEY = os.getenv(
    "SSH_KEY_PATH",
    os.path.join(os.path.expanduser("~"), ".ssh", "dr_dashboard_key")
)

SSH_PRIVATE_KEY = os.getenv("SSH_PRIVATE_KEY")

FAILOVER_DB = os.getenv(
    "FAILOVER_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "failover_history.db")
)

REQUEST_TIMEOUT = 5

# Render runs behind a reverse proxy.
app.wsgi_app = ProxyFix(
    app.wsgi_app,
    x_for=1,
    x_proto=1,
    x_host=1
)


# --------------------------------------------------
# DATABASE
# --------------------------------------------------

def get_db_connection():
    connection = sqlite3.connect(FAILOVER_DB, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def setup_failover_database():
    connection = get_db_connection()

    connection.execute("""
        CREATE TABLE IF NOT EXISTS failover_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_time TEXT NOT NULL,
            source_server TEXT NOT NULL,
            recovery_server TEXT NOT NULL,
            event_type TEXT NOT NULL,
            status TEXT NOT NULL,
            rto_seconds REAL,
            details TEXT
        )
    """)

    connection.commit()
    connection.close()


def save_failover_event(rto, details):
    connection = get_db_connection()

    connection.execute("""
        INSERT INTO failover_events (
            event_time,
            source_server,
            recovery_server,
            event_type,
            status,
            rto_seconds,
            details
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        datetime.now(timezone.utc).isoformat(),
        "VM1",
        "VM2",
        "MANUAL_FAILOVER",
        "SUCCESS",
        rto,
        details
    ))

    connection.commit()
    connection.close()


# --------------------------------------------------
# SSH CONNECTION TO PRIMARY SERVER
# --------------------------------------------------

def get_backup_data():

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    try:

        if SSH_PRIVATE_KEY:
            import io
            private_key = paramiko.Ed25519Key.from_private_key(
                io.StringIO(SSH_PRIVATE_KEY)
            )
        else:
            private_key = None

        ssh.connect(
            hostname=VM_HOST,
            username=VM_USER,
            key_filename=SSH_KEY if not private_key else None,
            pkey=private_key,
            timeout=REQUEST_TIMEOUT,
            banner_timeout=REQUEST_TIMEOUT,
            auth_timeout=REQUEST_TIMEOUT,
            allow_agent=False,
            look_for_keys=False
        )

        command = (
            "python3 ~/dr-simulator/database/dashboard_status.py"
        )

        stdin, stdout, stderr = ssh.exec_command(
            command,
            timeout=REQUEST_TIMEOUT
        )

        output = stdout.read().decode()
        error = stderr.read().decode()

        if error:
            raise Exception(error)

        return json.loads(output)

    finally:
        ssh.close()


# --------------------------------------------------
# RECOVERY SERVER MONITORING
# --------------------------------------------------

def get_recovery_status():

    try:

        with urllib.request.urlopen(
            VM2_RECOVERY_URL,
            timeout=REQUEST_TIMEOUT
        ) as response:

            data = json.loads(response.read().decode())

            return {
                "status": data.get("status", "UNKNOWN"),
                "role": data.get("role", "UNKNOWN"),
                "server": data.get("server", "VM2"),
                "activated_at": data.get("activated_at")
            }

    except Exception as error:

        return {
            "status": "OFFLINE",
            "role": "RECOVERY_SERVER",
            "server": "VM2",
            "error": str(error)
        }


# --------------------------------------------------
# DASHBOARD
# --------------------------------------------------

@app.route("/")
def dashboard():
    return render_template("index.html")


# --------------------------------------------------
# BACKUP STATUS API
# --------------------------------------------------

@app.route("/api/backup-status")
def backup_status():

    try:

        data = get_backup_data()

        return jsonify(data)

    except Exception as error:

        return jsonify({
            "database": "disconnected",
            "status": "UNAVAILABLE",
            "error": str(error)
        }), 503


# --------------------------------------------------
# RECOVERY STATUS API
# --------------------------------------------------

@app.route("/api/recovery-status")
def recovery_status():

    data = get_recovery_status()

    status_code = (
        200 if data["status"] == "ONLINE" else 503
    )

    return jsonify(data), status_code


# --------------------------------------------------
# MANUAL FAILOVER API
# --------------------------------------------------

@app.route("/api/failover", methods=["POST"])
def activate_failover():

    start_time = time.perf_counter()

    try:

        request = urllib.request.Request(
            VM2_ACTIVATE_URL,
            data=b"",
            method="POST"
        )

        with urllib.request.urlopen(
            request,
            timeout=10
        ) as response:

            result = json.loads(response.read().decode())

        if result.get("status") == "ACTIVATED":

            rto = round(
                time.perf_counter() - start_time,
                3
            )

            save_failover_event(
                rto,
                "VM2 successfully activated by Flask controller."
            )

            return jsonify({
                "success": True,
                "message": "VM2 recovery server activated successfully.",
                "server": "VM2",
                "role": "ACTIVE",
                "rto_seconds": rto,
                "activation": result
            })

        if result.get("status") == "ALREADY_ACTIVE":

            return jsonify({
                "success": True,
                "message": "VM2 is already ACTIVE.",
                "server": "VM2",
                "role": "ACTIVE",
                "rto_seconds": None
            })

        return jsonify({
            "success": False,
            "message": "Unexpected activation response.",
            "activation": result
        }), 500

    except Exception as error:

        return jsonify({
            "success": False,
            "message": "Failover activation failed.",
            "error": str(error)
        }), 503


# --------------------------------------------------
# FAILOVER HISTORY
# --------------------------------------------------

@app.route("/api/failover-history")
def failover_history():

    try:

        connection = get_db_connection()

        rows = connection.execute("""
            SELECT *
            FROM failover_events
            ORDER BY id DESC
            LIMIT 10
        """).fetchall()

        connection.close()

        return jsonify({
            "history": [dict(row) for row in rows]
        })

    except Exception as error:

        return jsonify({
            "error": str(error),
            "history": []
        }), 500


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.route("/health")
def health():

    return jsonify({
        "status": "healthy",
        "application": "Cloud Disaster Recovery Simulator",
        "timestamp": datetime.now(timezone.utc).isoformat()
    })


# --------------------------------------------------
# APPLICATION STARTUP
# --------------------------------------------------

with app.app_context():
    setup_failover_database()


if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000)),
        debug=False
    )
