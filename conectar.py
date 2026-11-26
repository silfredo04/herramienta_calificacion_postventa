"""
Conecta a las BD Oracle de JAMAR usando los secretos de AWS Secrets Manager,
replicando exactamente la logica de sdk.py (getConnection).
No imprime passwords.
"""
import json
import subprocess
import inspect
import sys

import oracledb

CLIENT_DIR = r"C:\instantclient_21_3"
oracledb.init_oracle_client(lib_dir=CLIENT_DIR)  # thick mode (igual que sdk.py)

SECRETS = {
    ("JA", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD",
    ("JA", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV",
    ("JP", "prd"): "JAMAR_DB_SEUS_DATABASE_PRD_JP",
    ("JP", "dev"): "JAMAR_DB_SEUS_DATABASE_DEV_JP",
}


def get_secret(name, region="us-east-1"):
    out = subprocess.run(
        ["aws", "secretsmanager", "get-secret-value",
         "--secret-id", name, "--region", region],
        capture_output=True, text=True, check=True,
    )
    payload = json.loads(out.stdout)
    blob = payload.get("SecretString")
    if blob is None:
        import base64
        blob = base64.b64decode(payload["SecretBinary"]).decode()
    return json.loads(blob)


def connect(company, environment):
    secret_name = SECRETS[(company, environment)]
    cred = get_secret(secret_name)
    # dbname se pasa como 3er argumento posicional de makedsn => SID
    dsn = oracledb.makedsn(cred["host"], int(cred["port"]), sid=cred["dbname"])
    con = oracledb.connect(user=cred["username"], password=cred["password"], dsn=dsn)
    return con, cred, secret_name


if __name__ == "__main__":
    print("makedsn signature:", inspect.signature(oracledb.makedsn))
    print()
    targets = [(c, e) for c in ("JA", "JP") for e in ("prd", "dev")]
    for company, environment in targets:
        name = SECRETS[(company, environment)]
        try:
            con, cred, _ = connect(company, environment)
            cur = con.cursor()
            cur.execute("SELECT banner FROM v$version WHERE ROWNUM = 1")
            banner = cur.fetchone()[0]
            cur.execute("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA'), SYS_CONTEXT('USERENV','DB_NAME'), SYS_CONTEXT('USERENV','SESSION_USER') FROM dual")
            schema, dbname, sess = cur.fetchone()
            cur.close()
            con.close()
            print(f"[OK] {company}/{environment}  secret={name}")
            print(f"     host={cred['host']}:{cred['port']}  dbname={cred['dbname']}  user={cred['username']}")
            print(f"     server: {banner}")
            print(f"     schema={schema}  db={dbname}  session_user={sess}")
            print()
        except Exception as e:
            print(f"[FAIL] {company}/{environment}  secret={name}")
            print(f"       {type(e).__name__}: {str(e)[:200]}")
            print()
