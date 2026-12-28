"""Real authenticator interoperability test in a disposable database only."""
import secrets
import sys
import tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PyQt6.QtWidgets import QApplication,QInputDialog,QLineEdit,QMessageBox
from core.owner_auth import OwnerAuth
app=QApplication([])
with tempfile.TemporaryDirectory(prefix='zorvex-mfa-test-') as directory:
    auth=OwnerAuth(Path(directory)/'test.db')
    password=secrets.token_urlsafe(32)
    auth.enroll(password)
    secret=auth.begin_mfa(password)
    code,ok=QInputDialog.getText(None,'Temporary Zorvex authenticator test',
        'Add a TEMPORARY authenticator entry: Zorvex test\n'
        'Time based, SHA1, 6 digits, 30 seconds.\n'
        'Secret: '+secret+'\nEnter its current code below (never in chat):',QLineEdit.EchoMode.Password)
    if not ok: raise SystemExit('TEST_CANCELLED')
    for attempt in range(5):
        try:
            auth.confirm_mfa(code.strip())
            break
        except PermissionError:
            if attempt == 4:
                raise SystemExit("ENROLLMENT_NOT_VERIFIED")
            code,ok=QInputDialog.getText(None,"Code not accepted",
                "Check that the temporary entry is time-based, SHA1, 6 digits, 30 seconds.\nEnter a fresh code; the original five-minute enrollment limit still applies:",QLineEdit.EchoMode.Password)
            if not ok: raise SystemExit("TEST_CANCELLED")
    print('REAL_AUTHENTICATOR_ENROLLMENT_VERIFIED',flush=True)
    assert auth.login(password,otp=code) is None
    print('CONSUMED_CODE_REPLAY_REJECTED',flush=True)
    code,ok=QInputDialog.getText(None,'Verify a fresh authenticator code',
        'Wait until the authenticator displays a NEW code, then enter it here:',QLineEdit.EchoMode.Password)
    if not ok: raise SystemExit('TEST_CANCELLED')
    token=auth.login(password,otp=code)
    if token is None: raise SystemExit('FRESH_CODE_VERIFICATION_FAILED')
    print('REAL_AUTHENTICATOR_LOGIN_VERIFIED',flush=True)
    auth.revoke(token)
    QMessageBox.information(None,'Test complete','Authenticator enrollment and login passed.\nYour real Zorvex account was not changed.\nDelete the temporary Zorvex test entry from your authenticator.')
print('DISPOSABLE_MFA_DATABASE_REMOVED',flush=True)
