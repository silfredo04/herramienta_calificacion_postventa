"""
consultar_sap_hana.py  --  Consulta de solo lectura a las tablas de SAP sobre HANA.

  Credenciales: sap_hana_credenciales.json  (amb: qas | dev | prd; dev = qas)

Ejemplos
--------
  # estado de la conexion
  python consultar_sap_hana.py --amb qas --salud

  # SQL libre (siempre SELECT; el limite se agrega solo)
  python consultar_sap_hana.py --amb qas --sql "select top 10 vbeln, auart, kunnr from vbak order by erdat desc"
  python consultar_sap_hana.py --amb qas --sql-file consulta.sql --csv salida.csv

  # una tabla con filtros
  python consultar_sap_hana.py --amb qas --tabla VBAK --where "vbeln = '7040813858'" --limit 5
  python consultar_sap_hana.py --amb qas --tabla VBAP --where "vbeln = '7040813858'" --sin-mandt

  # metadatos
  python consultar_sap_hana.py --amb qas --tablas "VBA%" 
  python consultar_sap_hana.py --amb qas --columnas VBAK

  # atajos de documentos
  python consultar_sap_hana.py --amb qas --pedido 7040813858
  python consultar_sap_hana.py --amb qas --entrega 84185638
  python consultar_sap_hana.py --amb qas --factura 3577459

Notas
-----
  * Solo permite SELECT / WITH.  Cualquier DML/DDL se rechaza antes de llegar a SAP.
  * El esquema por defecto es SAPABAP1; si no existe se autodetecta (SAPABAP1, SAPR3...).
  * --sin-mandt desactiva el filtro MANDT (por defecto usa el mandante del config, 400).
  * Salidas: tabla en pantalla, --csv archivo.csv, --json archivo.json.
"""
import argparse
import csv
import json
import os
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from hdbcli import dbapi

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_FILE = os.path.join(os.path.dirname(BASE), "sap_hana_credenciales.json")

MAX_ROWS_DEF = 500
ANCHO_DEF = 60

# --------------------------------------------------------------------------- #
# configuracion / conexion
# --------------------------------------------------------------------------- #
ALIAS_AMB = {"dev": "qas"}  # el DEV de SAP HANA es el sistema QAS (QS4)


def cargar_cfg(amb):
    amb = ALIAS_AMB.get(amb, amb)
    if not os.path.exists(CFG_FILE):
        sys.exit(f"No existe {CFG_FILE}")
    with open(CFG_FILE, encoding="utf-8-sig") as fh:
        cfg = json.load(fh)
    if amb not in cfg:
        sys.exit(f"Ambiente '{amb}' no configurado. Disponibles: {', '.join(cfg)}")
    return cfg[amb]


def conectar(cfg, timeout=30):
    kw = dict(address=cfg["host"], port=int(cfg["port"]),
              user=cfg["user"], password=cfg["password"],
              communicationTimeout=timeout * 1000)
    try:
        con = dbapi.connect(**kw)
    except TypeError:
        kw.pop("communicationTimeout", None)
        con = dbapi.connect(**kw)
    return con


def detectar_esquema(con, preferido):
    cur = con.cursor()
    try:
        cur.execute("select count(*) from sys.tables where schema_name = ?", (preferido,))
        if (cur.fetchone() or [0])[0] > 0:
            return preferido
        cur.execute("""select schema_name, count(*) c
                         from sys.tables
                        where schema_name like 'SAP%'
                        group by schema_name
                        order by c desc""")
        filas = cur.fetchall()
        if filas:
            return filas[0][0]
    finally:
        cur.close()
    return preferido


def columnas_tabla(con, esquema, tabla):
    cur = con.cursor()
    try:
        cur.execute("""select column_name, data_type_name, length, scale, is_nullable
                         from sys.table_columns
                        where schema_name = ? and table_name = ?
                        order by position""", (esquema, tabla.upper()))
        return cur.fetchall()
    finally:
        cur.close()


# --------------------------------------------------------------------------- #
# validacion sql (solo lectura)
# --------------------------------------------------------------------------- #
def _sin_comentarios(sql):
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql


def validar_select(sql):
    limpio = _sin_comentarios(sql).strip().rstrip(";").strip()
    if not limpio:
        raise ValueError("SQL vacio")
    if ";" in limpio:
        raise ValueError("Solo se permite UNA sentencia (no use ';')")
    primera = limpio.split()[0].upper()
    if primera not in ("SELECT", "WITH"):
        raise ValueError("Solo se permiten consultas SELECT / WITH (herramienta de solo lectura)")
    if re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|UPSERT|DROP|ALTER|CREATE|TRUNCATE|"
                 r"GRANT|REVOKE|CALL|EXEC|EXECUTE|DO|COMMIT|ROLLBACK)\b", limpio, re.I):
        raise ValueError("La sentencia contiene una operacion no permitida (solo lectura)")
    return limpio


def con_limite(sql, n):
    s = sql.strip().rstrip(";").strip()
    if re.search(r"\blimit\s+\d+\s*$", s, re.I) or re.search(r"\btop\s+\d+\b", s, re.I):
        return s
    return s + f"\n limit {int(n)}"


def ejecutar(con, sql, params=None):
    t0 = time.time()
    cur = con.cursor()
    try:
        cur.execute(sql, params or ())
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchall()
        return cols, rows, time.time() - t0
    finally:
        cur.close()


# --------------------------------------------------------------------------- #
# salida
# --------------------------------------------------------------------------- #
def _txt(v):
    if v is None:
        return "NULL"
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8", "replace")
        except Exception:
            return repr(v)
    s = str(v)
    return s.replace("\r", " ").replace("\n", " ")


def imprimir_tabla(cols, rows, ancho=ANCHO_DEF, titulo=None):
    if titulo:
        print(f"\n### {titulo}")
    if not cols:
        print("  (sin columnas)")
        return
    datos = [[_txt(v) for v in r] for r in rows]
    anchos = []
    for i, c in enumerate(cols):
        largo = max([len(str(c))] + [len(r[i]) for r in datos]) if datos else len(str(c))
        anchos.append(min(largo, ancho))
    cab = "  ".join(str(c)[:anchos[i]].ljust(anchos[i]) for i, c in enumerate(cols))
    print("  " + cab)
    print("  " + "  ".join("-" * a for a in anchos))
    for r in datos:
        print("  " + "  ".join(r[i][:anchos[i]].ljust(anchos[i]) for i in range(len(cols))))


def exportar(cols, rows, ruta, tipo):
    if tipo == "csv":
        with open(ruta, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(cols)
            for r in rows:
                w.writerow([_txt(v) for v in r])
    else:
        datos = [dict(zip(cols, [(_txt(v) if not isinstance(v, (int, float)) else v) for v in r])) for r in rows]
        with open(ruta, "w", encoding="utf-8") as fh:
            json.dump(datos, fh, ensure_ascii=False, indent=1, default=str)
    print(f"  -> guardado: {ruta}  ({len(rows)} filas)")


def correr(con, sql, args, titulo=None, params=None, exportar_salida=True):
    try:
        cols, rows, seg = ejecutar(con, con_limite(validar_select(sql), args.limit), params)
    except Exception as e:
        msg = str(e).replace("\n", " ")
        print(f"  ERROR: {msg[:400]}")
        return None, None
    imprimir_tabla(cols, rows, args.ancho, titulo)
    print(f"  ({len(rows)} filas, {seg:.2f}s)")
    if exportar_salida:
        if args.csv:
            exportar(cols, rows, args.csv, "csv")
        if args.json:
            exportar(cols, rows, args.json, "json")
    return cols, rows


# --------------------------------------------------------------------------- #
# atajos
# --------------------------------------------------------------------------- #
def salud(con, cfg, args, esquema):
    cur = con.cursor()
    print(f"  ambiente : {args.amb}  ({cfg.get('sistema','?')})")
    print(f"  host     : {cfg['host']}:{cfg['port']}")
    print(f"  usuario  : {cfg['user']}")
    print(f"  esquema  : {esquema}")
    try:
        cur.execute("select current_user, current_schema from dummy")
        print(f"  sesion   : {cur.fetchone()}")
    except Exception as e:
        print("  sesion   : ERROR", str(e)[:120])
    try:
        cur.execute("select database_name, version from sys.m_database")
        print(f"  base     : {cur.fetchall()}")
    except Exception:
        pass
    try:
        cur.execute("select count(*) from sys.tables where schema_name = ?", (esquema,))
        print(f"  tablas   : {cur.fetchone()[0]}")
    except Exception:
        pass
    try:
        cur.execute(f"select count(*) from {esquema}.vbak where mandt = ?", (str(cfg.get("mandante", "400")),))
        print(f"  VBAK     : {cur.fetchone()[0]} pedidos (mandante {cfg.get('mandante','400')})")
    except Exception:
        pass
    cur.close()


def listar_tablas(con, esquema, patron, args):
    sql = """select table_name, table_type
               from sys.tables
              where schema_name = ?
                and upper(table_name) like ?
              order by table_name"""
    params = [esquema, (patron or "%").upper().replace("*", "%")]
    cols, rows, seg = ejecutar(con, sql, params)
    rows = rows[: args.limit]
    imprimir_tabla(cols, rows, max(args.ancho, 20), f"tablas {esquema} ~ {patron or '*'}")
    print(f"  ({len(rows)} filas, {seg:.2f}s)")


def ver_columnas(con, esquema, tabla, args):
    cols, rows, seg = ejecutar(con, """select column_name, data_type_name, length, scale, is_nullable
                                         from sys.table_columns
                                        where schema_name = ? and table_name = ?
                                        order by position""", (esquema, tabla.upper()))
    if not rows:
        print(f"  La tabla {esquema}.{tabla.upper()} no existe o no tiene columnas visibles.")
        return
    imprimir_tabla(cols, rows, max(args.ancho, 24), f"columnas {esquema}.{tabla.upper()}")
    print(f"  ({len(rows)} columnas, {seg:.2f}s)")


def _tiene_mandt(con, esquema, tabla):
    try:
        return any(c[0].upper() == "MANDT" for c in columnas_tabla(con, esquema, tabla))
    except Exception:
        return False


def consultar_tabla(con, esquema, tabla, args):
    t = tabla.upper()
    sql = f"select * from {esquema}.{t}"
    params = []
    cond = []
    if not args.sin_mandt and _tiene_mandt(con, esquema, t):
        cond.append("mandt = ?")
        params.append(str(args.mandt))
    if args.where:
        cond.append(f"({args.where})")
    if cond:
        sql += " where " + " and ".join(cond)
    if args.order:
        sql += f" order by {args.order}"
    correr(con, sql, args, f"{esquema}.{t}", tuple(params))


def _q(con, sql, params, args, titulo):
    return correr(con, sql, args, titulo, params, exportar_salida=False)


def traza_pedido(con, esquema, mandt, vbeln, args):
    m = str(mandt)
    _q(con, f"""select vbeln, auart, kunnr, bstkd, erdat, audat, netwr, waerk,
                       vkorg, vtweg, spart, gbstk, lfstk, fkstk, abgru
                  from {esquema}.vbak where mandt = ? and vbeln = ?""", (m, vbeln), args, f"VBAK {vbeln}")

    _q(con, f"""select posnr, matnr, arktx, kwmeng, vrkme, werks, lgort, abgru, netwr, waerk
                  from {esquema}.vbap where mandt = ? and vbeln = ?
                 order by posnr""", (m, vbeln), args, f"VBAP {vbeln}")

    _q(con, f"""select vbelv, posnv, vbeln, posnn, vbtyp_n, rfmng, meins, erdat
                  from {esquema}.vbfa
                 where mandt = ? and (vbelv = ? or vbeln = ?)
                 order by erdat""", (m, vbeln, vbeln), args, f"VBFA flujo {vbeln}")

    # entregas del pedido
    _q(con, f"""select l.vbeln, l.lfart, l.erdat, l.wadat, l.wadat_ist, l.wbstk,
                       i.posnr, i.matnr, i.lfimg, i.meins, i.werks
                  from {esquema}.likp l
                  join {esquema}.lips i on i.mandt = l.mandt and i.vbeln = l.vbeln
                 where l.mandt = ?
                   and l.vbeln in (select vbeln from {esquema}.vbfa
                                    where mandt = ? and vbelv = ? and vbtyp_n in ('J','T'))
                 order by l.vbeln, i.posnr""", (m, m, vbeln), args, f"entregas de {vbeln}")

    # facturas
    _q(con, f"""select k.vbeln, k.fkart, k.fkdat, k.netwr, k.waerk, k.belnr, k.budat,
                       p.posnr, p.matnr, p.fkimg, p.meins
                  from {esquema}.vbrk k
                  join {esquema}.vbrp p on p.mandt = k.mandt and p.vbeln = k.vbeln
                 where k.mandt = ?
                   and k.vbeln in (select vbeln from {esquema}.vbfa
                                    where mandt = ? and vbelv = ? and vbtyp_n in ('M','O','P'))
                 order by k.vbeln, p.posnr""", (m, m, vbeln), args, f"facturas de {vbeln}")


def traza_entrega(con, esquema, mandt, vbeln, args):
    m = str(mandt)
    _q(con, f"""select vbeln, lfart, erdat, wadat, wadat_ist, wbstk, kunnr, vstel,
                       bolnr, expdat
                  from {esquema}.likp where mandt = ? and vbeln = ?""", (m, vbeln), args, f"LIKP {vbeln}")
    _q(con, f"""select posnr, matnr, arktx, lfimg, meins, werks, lgort, charg, vbeln
                  from {esquema}.lips where mandt = ? and vbeln = ?
                 order by posnr""", (m, vbeln), args, f"LIPS {vbeln}")
    _q(con, f"""select vbelv, posnv, vbeln, posnn, vbtyp_n, rfmng, meins
                  from {esquema}.vbfa
                 where mandt = ? and (vbelv = ? or vbeln = ?)""", (m, vbeln, vbeln), args, f"VBFA flujo {vbeln}")
    _q(con, f"""select k.vbeln, k.fkart, k.fkdat, k.netwr, k.waerk, k.belnr, k.budat
                  from {esquema}.vbrk k
                 where k.mandt = ?
                   and k.vbeln in (select vbeln from {esquema}.vbfa
                                    where mandt = ? and vbelv = ? and vbtyp_n in ('M','O','P'))""",
       (m, m, vbeln), args, f"facturas de la entrega {vbeln}")


def traza_factura(con, esquema, mandt, vbeln, args):
    m = str(mandt)
    _q(con, f"""select vbeln, fkart, fkdat, belnr, gjahr, budat, netwr, waerk, kunnr, vkorg
                  from {esquema}.vbrk where mandt = ? and vbeln = ?""", (m, vbeln), args, f"VBRK {vbeln}")
    _q(con, f"""select posnr, matnr, arktx, fkimg, meins, netwr, waerk, aubel, aupos
                  from {esquema}.vbrp where mandt = ? and vbeln = ?
                 order by posnr""", (m, vbeln), args, f"VBRP {vbeln}")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Consulta de solo lectura a tablas SAP (HANA)")
    ap.add_argument("--amb", default="qas", choices=["qas", "dev", "prd"], help="ambiente (default qas; dev = qas)")
    ap.add_argument("--esquema", help="esquema SAP (default: el del config / autodetectado)")
    ap.add_argument("--mandt", default=None, help="mandante (default: el del config)")
    ap.add_argument("--sin-mandt", action="store_true", help="no filtrar MANDT")

    g = ap.add_argument_group("consultas")
    g.add_argument("--sql", help="sentencia SELECT")
    g.add_argument("--sql-file", help="archivo .sql")
    g.add_argument("--tabla", help="tabla a consultar (ej. VBAK)")
    g.add_argument("--where", help="filtro adicional para --tabla")
    g.add_argument("--order", help="order by para --tabla")
    g.add_argument("--tablas", nargs="?", const="%", help="listar tablas por patron (ej. VBA*)")
    g.add_argument("--columnas", help="columnas de una tabla")

    d = ap.add_argument_group("atajos de documentos")
    d.add_argument("--pedido", help="pedido de venta (VBAK/VBAP/VBFA/entregas/facturas)")
    d.add_argument("--entrega", help="entrega (LIKP/LIPS)")
    d.add_argument("--factura", help="factura (VBRK/VBRP)")

    s = ap.add_argument_group("salida / varios")
    s.add_argument("--limit", type=int, default=MAX_ROWS_DEF, help=f"maximo de filas (default {MAX_ROWS_DEF})")
    s.add_argument("--ancho", type=int, default=ANCHO_DEF, help=f"ancho maximo por columna (default {ANCHO_DEF})")
    s.add_argument("--csv", help="exportar resultado a CSV")
    s.add_argument("--json", help="exportar resultado a JSON")
    s.add_argument("--timeout", type=int, default=60, help="timeout de comunicacion en segundos")
    s.add_argument("--salud", action="store_true", help="probar conexion y mostrar datos del sistema")

    args = ap.parse_args()
    if not any([args.sql, args.sql_file, args.tabla, args.tablas is not None,
                args.columnas, args.pedido, args.entrega, args.factura, args.salud]):
        ap.print_help()
        return

    cfg = cargar_cfg(args.amb)
    if args.mandt is None:
        args.mandt = str(cfg.get("mandante", "400"))

    esquema = args.esquema or cfg.get("schema", "SAPABAP1")

    print(f"=== SAP HANA | {args.amb.upper()} {cfg.get('sistema','')} | {cfg['host']}:{cfg['port']} ===")
    try:
        con = conectar(cfg, args.timeout)
    except Exception as e:
        print(f"  NO SE PUDO CONECTAR: {str(e)[:300]}")
        sys.exit(2)

    try:
        esquema = detectar_esquema(con, esquema)
        try:
            cur = con.cursor()
            cur.execute(f'SET SCHEMA "{esquema}"')
            cur.close()
        except Exception:
            pass

        if args.salud:
            salud(con, cfg, args, esquema)
        if args.tablas is not None:
            listar_tablas(con, esquema, args.tablas, args)
        if args.columnas:
            ver_columnas(con, esquema, args.columnas, args)
        if args.tabla:
            consultar_tabla(con, esquema, args.tabla, args)
        if args.pedido:
            traza_pedido(con, esquema, args.mandt, args.pedido, args)
        if args.entrega:
            traza_entrega(con, esquema, args.mandt, args.entrega, args)
        if args.factura:
            traza_factura(con, esquema, args.mandt, args.factura, args)
        if args.sql or args.sql_file:
            if args.sql_file:
                with open(args.sql_file, encoding="utf-8-sig") as fh:
                    sql = fh.read()
            elif args.sql.strip() == "-":
                sql = sys.stdin.read()
            else:
                sql = args.sql
            correr(con, sql, args, "consulta")
    finally:
        try:
            con.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
