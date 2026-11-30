
from flask import Flask, render_template, jsonify
import paramiko
import json
import os
import urllib.request
import urllib.error

app = Flask(__name__)

VM_HOST = "192.168.56.101"
VM_USER = "ritamdutta"
VM2_RECOVERY_URL = "http://192.168.56.102:8080/health"

SSH_KEY = os.path.join(
    os.path.expanduser("~"),
    ".ssh",
    "dr_dashboard_key"
)


def get_backup_data():
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()

    try:
        ssh.connect(
            hostname=VM_HOST,
            username=VM_USER,
            key_filename=SSH_KEY,
            timeout=10
        )

        command = "python3 ~/dr-simulator/database/dashboard_status.py"
        stdin, stdout, stderr = ssh.exec_command(command)

        output = stdout.read().decode()
        error = stderr.read().decode()

        if error:
            raise Exception(error)

        return json.loads(output)

    finally:
        ssh.close()


def get_recovery_status():
    try:
        with urllib.request.urlopen(
            VM2_RECOVERY_URL,
            timeout=5
        ) as response:
            data = json.loads(response.read().decode())

            return {
                "status": data.get("status", "UNKNOWN"),
                "role": data.get("role", "UNKNOWN"),
                "server": data.get("server", "UNKNOWN")
            }

    except Exception as error:
        return {
            "status": "OFFLINE",
            "role": "RECOVERY_SERVER",
            "server": "VM2",
            "error": str(error)
        }


@app.route("/")
def dashboard():
    return render_template("index.html")


@app.route("/api/backup-status")
def backup_status():
    try:
        data = get_backup_data()
        return jsonify(data)

    except Exception as error:
        return jsonify({
            "database": "disconnected",
            "error": str(error)
        }), 500


@app.route("/api/recovery-status")
def recovery_status():
    data = get_recovery_status()

    status_code = 200 if data["status"] == "ONLINE" else 503

    return jsonify(data), status_code


if __name__ == "__main__":
    app.run(debug=True)
