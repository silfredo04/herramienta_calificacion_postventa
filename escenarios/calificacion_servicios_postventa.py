"""
calificacion_servicios_postventa.py  --  Consultas REA Automatico: Calificacion Servicios de Postventa.

QUE HACE
  Detecta servicios de postventa (pedidos SAP de recogida / entrega) cuya mercancia YA se movio en SAP
  (MSEG) y que en SEUS (JAMAR.SERVICIO_SALESFORCE) no estan calificados, y los califica.

  RECOGIDA  (--etapa REC)   clases ZSRT, ZSN1, ZRCP, ZSRC  | movimiento MSEG 931 (entrada)
            -> SERVICIO_SALESFORCE:  CALIFICADO_R = 'S'  y  ETAPA_REC = 'S'   (solo si no tienen ese valor)
  ENTREGA   (--etapa ENT)   clases ZSCC, ZSCP, ZSCE        | movimiento MSEG 601 (salida)
            -> SERVICIO_SALESFORCE:  CALIFICADO_E = 'S'  y  ETAPA_ENT = 'S'   (solo si no tienen ese valor)
  --etapa AMBAS (default) corre las dos.

FLUJO
  1. SAP HANA (solo lectura): VBAK (clase + ERDAT >= --desde + sociedad del pais) con entrega (LIPS) que
     tenga movimiento MSEG (931 / 601) y al menos una posicion no rechazada (ABGRU vacio/NULL).
  2. Oracle SEUS: cruza el BSTNK con SERVICIO_SALESFORCE.NUM_PEDIDO (= AGENCIA-PERIODO-NRO_CASO); si no
     aparece, por NUM_CASO (3.er bloque del BSTNK). C_EMP = pais.
  3. Clasifica y, solo con --ejecutar, hace el UPDATE.

CLASIFICACION
  ACTUALIZAR    falta CALIFICADO_x='S' y/o ETAPA_x='S' -> se actualiza.
  YA_OK         ya tiene CALIFICADO_x='S' y ETAPA_x='S' -> no se toca.
  SIN_CASO      el BSTNK no corresponde a ningun caso de SERVICIO_SALESFORCE (otro pais, pedido no
                generado por Salesforce, formato distinto) -> solo se informa.
  La columna PED_SF dice si el pedido SAP coincide con NUM_PEDIDO_SAP_R / NUM_PEDIDO_SAP_E del caso
  (informativa: un caso reprogramado puede tener varios pedidos).

REGLAS
  * HANA solo lectura. Oracle: simulacion por defecto; solo escribe con --ejecutar.
  * Default PRD. Pais no se asume: --pais JA (Colombia) / JP (Panama) es obligatorio.
  * Snapshot JSON (estado anterior de las filas a tocar) en snapshots/ antes de actualizar.
  * UPDATE por caso con COMMIT individual; verifica rowcount=1 y relee al final.
  * Solo se tocan CALIFICADO_x y ETAPA_x (no FECHA_MODIFICACION ni otras columnas).
  * NOTA: el comentario de la columna ETAPA_x en la tabla lista P/V/B/F; el valor 'S' lo define la
    regla de negocio de este escenario.

EJEMPLOS
  python escenarios\\calificacion_servicios_postventa.py --pais JA                      # diagnostico REC+ENT
  python escenarios\\calificacion_servicios_postventa.py --pais JA --etapa REC --csv rec.csv
  python escenarios\\calificacion_servicios_postventa.py --pais JA --pedidos "95-2026-01601956"
  python escenarios\\calificacion_servicios_postventa.py --pais JA --ejecutar            # aplica
"""
import argparse
import csv
import datetime
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(BASE)
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "consultas"))

import consultar_sap_hana as h  # noqa: E402

SOCIEDAD = {"JA": "COMJ", "JP": "PAMJ"}
SNAP_DIR = os.path.join(RAIZ, "snapshots")

# Definicion de cada etapa: clases SAP, movimiento de inventario y columnas SEUS a poner en 'S'.
ETAPAS = {
    "REC": dict(nombre="RECOGIDA", clases=("ZSRT", "ZSN1", "ZRCP", "ZSRC"), bwart="931",
                col_cal="calificado_r", col_eta="etapa_rec", col_ped="num_pedido_sap_r"),
    "ENT": dict(nombre="ENTREGA", clases=("ZSCC", "ZSCP", "ZSCE"), bwart="601",
                col_cal="calificado_e", col_eta="etapa_ent", col_ped="num_pedido_sap_e"),
}

# Query HANA = el de la regla de negocio (+ filtro de sociedad por pais para no mezclar JA/JP).
SQL_HANA = """
SELECT vk.BSTNK pedido_oracle, vk.VBELN pedido_sap, vk.AUART clase_pedido, vk.ERDAT fecha_pedido
  FROM {S}.VBAK vk
 WHERE vk.AUART IN ({CLASES})
   AND vk.ERDAT >= '{DESDE}'
   AND vk.BUKRS_VF = '{SOC}'
   AND EXISTS (SELECT 1 FROM {S}.LIPS lp, {S}.MSEG m
                WHERE lp.VGBEL = vk.VBELN
                  AND lp.VBELN = m.VBELN_IM
                  AND m.BWART = '{BWART}')
   AND EXISTS (SELECT 1 FROM {S}.VBAP vp
                WHERE vp.VBELN = vk.VBELN
                  AND (vp.ABGRU = '' OR vp.ABGRU IS NULL))
 ORDER BY vk.VBELN
"""

SQL_ORACLE = """
SELECT num_caso, num_pedido, age_rem, per_rem, tipo_sol, estado,
       calificado_r, etapa_rec, num_pedido_sap_r, calificado_e, etapa_ent, num_pedido_sap_e
  FROM jamar.servicio_salesforce
 WHERE c_emp = :emp AND {FILTRO}
"""


def leer_hana(args, et):
    cfg = h.cargar_cfg(args.sap_amb)
    esq = cfg.get("schema", "SAPABAP1")
    con = h.conectar(cfg, args.timeout)
    try:
        esq = h.detectar_esquema(con, esq)
        sql = (SQL_HANA.replace("{S}", esq)
               .replace("{CLASES}", ",".join(f"'{c}'" for c in et["clases"]))
               .replace("{DESDE}", args.desde.replace("-", ""))
               .replace("{SOC}", SOCIEDAD[args.pais])
               .replace("{BWART}", et["bwart"]))
        cols, rows, seg = h.ejecutar(con, h.validar_select(sql))
        print(f"  HANA {args.sap_amb.upper()} [{et['nombre']}]: {len(rows)} pedido(s) con mov. {et['bwart']} "
              f"({', '.join(et['clases'])}) ({seg:.1f}s)")
        return [dict(zip([c.lower() for c in cols], r)) for r in rows]
    finally:
        con.close()


def _chunks(lst, n=500):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def leer_oracle(cur, emp, bstnks):
    """Devuelve (por_pedido, por_caso): dicts de filas de SERVICIO_SALESFORCE."""
    por_pedido, por_caso = {}, {}

    def correr(filtro, valores):
        for grupo in _chunks(valores):
            marcas = ",".join(f":v{i}" for i in range(len(grupo)))
            cur.execute(SQL_ORACLE.replace("{FILTRO}", filtro.format(marcas)),
                        dict(emp=emp, **{f"v{i}": v for i, v in enumerate(grupo)}))
            cols = [c[0].lower() for c in cur.description]
            for r in cur.fetchall():
                yield dict(zip(cols, r))

    for r in correr("num_pedido IN ({})", list(bstnks)):
        por_pedido.setdefault(r["num_pedido"], []).append(r)
    faltan = [b for b in bstnks if b not in por_pedido]
    casos = {}
    for b in faltan:
        p = (b or "").split("-")
        if len(p) == 3:
            casos.setdefault(p[2], []).append(b)
    for r in correr("num_caso IN ({})", list(casos)):
        por_caso.setdefault(r["num_caso"], []).append(r)
    return por_pedido, por_caso, casos


def clasificar(et, fila, por_pedido, por_caso, casos):
    """Una fila de HANA -> lista de resultados (normalmente 1)."""
    b = fila["pedido_oracle"]
    regs = por_pedido.get(b)
    via = "NUM_PEDIDO"
    if not regs:
        p = (b or "").split("-")
        regs = por_caso.get(p[2]) if len(p) == 3 else None
        via = "NUM_CASO"
    if not regs:
        x = dict(fila)
        x.update(clase="SIN_CASO", n_caso="", detalle="BSTNK sin caso en SERVICIO_SALESFORCE", via="", reg=None, ped_sf="",
                 cal_actual="", eta_actual="", estado_caso="", sync="SIN_CASO")
        return [x]
    salida = []
    for r in regs:
        x = dict(fila)
        cal, eta = r[et["col_cal"]], r[et["col_eta"]]
        coincide = "SI" if str(r[et["col_ped"]] or "").lstrip("0") == str(fila["pedido_sap"]).lstrip("0") else "NO"
        if cal == "S" and eta == "S":
            clase, det = "YA_OK", f"{et['col_cal']}='S' y {et['col_eta']}='S'"
        else:
            clase = "ACTUALIZAR"
            det = f"{et['col_cal']}: {cal!r}->'S' | {et['col_eta']}: {eta!r}->'S'"
        sync = "SINCRONIZADO" if (cal == "S" and eta in ("F", "S")) else "DESINCRONIZADO"
        x.update(clase=clase, n_caso=r["num_caso"], detalle=det, via=via, reg=r, ped_sf=coincide,
                 cal_actual=cal, eta_actual=eta, estado_caso=r["estado"], sync=sync)
        salida.append(x)
    return salida


def snapshot(cur, emp, etapa, casos):
    os.makedirs(SNAP_DIR, exist_ok=True)
    filas = []
    for grupo in _chunks(sorted(casos)):
        marcas = ",".join(f":v{i}" for i in range(len(grupo)))
        cur.execute(f"SELECT * FROM jamar.servicio_salesforce WHERE c_emp=:e AND num_caso IN ({marcas})",
                    dict(e=emp, **{f"v{i}": v for i, v in enumerate(grupo)}))
        cols = [c[0].lower() for c in cur.description]
        filas += [dict(zip(cols, r)) for r in cur.fetchall()]
    ruta = os.path.join(SNAP_DIR, f"calif_postventa_{etapa}_{emp}_{datetime.datetime.now():%Y%m%d_%H%M%S}.json")
    with open(ruta, "w", encoding="utf-8") as fh:
        json.dump({"servicio_salesforce": filas}, fh, ensure_ascii=False, indent=1, default=str)
    return ruta


def aplicar(con, args, etapa, et, a_actualizar):
    cur = con.cursor()
    ruta = snapshot(cur, args.pais, etapa, [x["n_caso"] for x in a_actualizar])
    print(f"  snapshot: {os.path.relpath(ruta, RAIZ)}")
    cc, ce = et["col_cal"], et["col_eta"]
    sql = (f"UPDATE jamar.servicio_salesforce SET {cc}='S', {ce}='S' "
           f"WHERE c_emp=:e AND num_caso=:c "
           f"AND ({cc} IS NULL OR {cc}<>'S' OR {ce} IS NULL OR {ce}<>'S')")
    ok = fail = 0
    for x in a_actualizar:
        try:
            cur.execute(sql, e=args.pais, c=x["n_caso"])
            if cur.rowcount == 1:
                con.commit()
                ok += 1
                print(f"  [OK ] {x['pedido_oracle']} caso {x['n_caso']}: {x['detalle']}")
            else:
                con.rollback()
                fail += 1
                print(f"  [ERR] {x['pedido_oracle']} caso {x['n_caso']}: rowcount={cur.rowcount} (ROLLBACK)")
        except Exception as e:  # noqa: BLE001
            con.rollback()
            fail += 1
            print(f"  [ERR] {x['pedido_oracle']} caso {x['n_caso']}: {e}")
    # verificacion final
    casos = sorted({x["n_caso"] for x in a_actualizar})
    malos = []
    for grupo in _chunks(casos):
        marcas = ",".join(f":v{i}" for i in range(len(grupo)))
        cur.execute(f"SELECT num_caso, {cc}, {ce} FROM jamar.servicio_salesforce WHERE c_emp=:e AND num_caso IN ({marcas})",
                    dict(e=args.pais, **{f"v{i}": v for i, v in enumerate(grupo)}))
        malos += [r for r in cur.fetchall() if r[1] != "S" or r[2] != "S"]
    print(f"  Resultado {et['nombre']}: OK={ok} error={fail} | verificacion: "
          f"{'todos en S' if not malos else str(len(malos)) + ' sin quedar en S: ' + str(malos[:5])}")


def procesar(args, etapa, con):
    et = ETAPAS[etapa]
    print(f"\n--- {et['nombre']} ---")
    filas = leer_hana(args, et)
    if args.pedidos:
        pedir = {p.strip() for p in args.pedidos.split(",")}
        filas = [f for f in filas if f["pedido_oracle"] in pedir]
    if not filas:
        print("  Nada en SAP para esta etapa.")
        return []
    cur = con.cursor()
    bstnks = sorted({f["pedido_oracle"] for f in filas if f["pedido_oracle"]})
    por_pedido, por_caso, casos = leer_oracle(cur, args.pais, bstnks)
    todos = []
    for f in filas:
        for x in clasificar(et, f, por_pedido, por_caso, casos):
            x["etapa"] = etapa
            todos.append(x)

    resumen = {}
    for x in todos:
        resumen[x["clase"]] = resumen.get(x["clase"], 0) + 1
    print("  Resumen:", ", ".join(f"{k}={v}" for k, v in sorted(resumen.items())))
    if args.detalle or args.ejecutar or len(todos) <= 40:
        mostrar = todos if args.detalle or len(todos) <= 40 else [x for x in todos if x["clase"] == "ACTUALIZAR"]
        print(f"\n  {'CLASE':<11} {'PEDIDO_ORACLE':<18} {'PED_SAP':<11} {'CASO':<10} {'PED_SF':<6} DETALLE")
        for x in mostrar:
            print(f"  {x['clase']:<11} {x['pedido_oracle']:<18} {x['pedido_sap']:<11} {x['n_caso']:<10} {x['ped_sf']:<6} {x['detalle']}")
    else:
        print("  (usar --detalle para listar todas las filas; el CSV las trae completas)")

    a_act, vistos = [], set()
    for x in todos:
        if x["clase"] == "ACTUALIZAR" and x["n_caso"] not in vistos:
            vistos.add(x["n_caso"])
            a_act.append(x)
    print(f"\n  A actualizar: {len(a_act)} caso(s).")
    if args.ejecutar and a_act:
        aplicar(con, args, etapa, et, a_act)
    return todos


def main():
    ap = argparse.ArgumentParser(description="Calificacion Servicios de Postventa (recogidas / entregas exitosas en SAP -> SERVICIO_SALESFORCE)")
    ap.add_argument("--pais", required=True, choices=["JA", "JP"], help="JA Colombia / JP Panama (no se asume)")
    ap.add_argument("--ambiente", "--amb", default="prd", choices=["prd", "dev"], help="Oracle (default prd)")
    ap.add_argument("--sap-amb", default="prd", choices=["prd", "qas", "dev"], help="HANA (default prd)")
    ap.add_argument("--etapa", default="AMBAS", choices=["REC", "ENT", "AMBAS"], help="recogida, entrega o ambas (default AMBAS)")
    ap.add_argument("--desde", default="2026-01-01", help="fecha de creacion minima del pedido (default 2026-01-01)")
    ap.add_argument("--pedidos", help="limitar a estos BSTNK (separados por coma)")
    ap.add_argument("--ejecutar", action="store_true", help="hace el UPDATE (sin esto: solo diagnostico)")
    ap.add_argument("--detalle", action="store_true", help="listar todas las filas (incluidas YA_OK)")
    ap.add_argument("--csv", help="exportar el diagnostico a CSV")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()

    from conectar import connect
    print(f"=== Calificacion Servicios de Postventa | {args.pais} {args.ambiente.upper()} | "
          f"{'EJECUTAR' if args.ejecutar else 'SIMULACION'} ===")
    con, _, _ = connect(args.pais, args.ambiente)
    etapas = ["REC", "ENT"] if args.etapa == "AMBAS" else [args.etapa]
    todos = []
    for e in etapas:
        todos += procesar(args, e, con)

    if args.csv and todos:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["etapa", "sincronia", "clase", "pedido_oracle", "pedido_sap", "clase_pedido", "fecha_pedido", "caso",
                        "calificado_actual", "etapa_actual", "estado_caso", "ped_sf", "detalle"])
            for x in todos:
                w.writerow([x["etapa"], x["sync"], x["clase"], x["pedido_oracle"], x["pedido_sap"], x["clase_pedido"],
                            x["fecha_pedido"], x["n_caso"], x["cal_actual"], x["eta_actual"], x["estado_caso"],
                            x["ped_sf"], x["detalle"]])
        print(f"\n  -> CSV: {args.csv}")
    if not args.ejecutar:
        print("\n  SIMULACION: no se actualizo nada. Para aplicar agregar --ejecutar.")
    con.close()


if __name__ == "__main__":
    main()
