# Calificación Servicios de Postventa (REA Automático – Escenario 2)

Herramienta: `escenarios/calificacion_servicios_postventa.py` (12/11/2026). Documentación completa en `DOCUMENTACION.pdf`.

## Qué hace
Detecta pedidos SAP de postventa cuya mercancía ya se movió (MSEG) y que en `JAMAR.SERVICIO_SALESFORCE` (Oracle) no están calificados, y los califica.

| Etapa | Clases (`VBAK.AUART`) | `MSEG.BWART` | Se actualiza (si no lo tiene) |
|---|---|---|---|
| `REC` recogida | ZSRT, ZSN1, ZRCP, ZSRC | 931 | `CALIFICADO_R='S'`, `ETAPA_REC='S'` |
| `ENT` entrega | ZSCC, ZSCP, ZSCE | 601 | `CALIFICADO_E='S'`, `ETAPA_ENT='S'` |

Filtros HANA: `ERDAT >= --desde`, sociedad por país (JA=`COMJ`, JP=`PAMJ`), al menos una posición sin rechazo (`ABGRU` vacío).
Cruce Oracle por `NUM_PEDIDO` (= `BSTNK`), alterno por `NUM_CASO`. Clases: `ACTUALIZAR`, `YA_OK`, `SIN_CASO`.

## Uso
```
python escenarios\calificacion_servicios_postventa.py --pais JA                 # diagnóstico (no escribe)
python escenarios\calificacion_servicios_postventa.py --pais JA --etapa REC --csv rec.csv
python escenarios\calificacion_servicios_postventa.py --pais JA --pedidos "95-2026-01601956"
python escenarios\calificacion_servicios_postventa.py --pais JA --ejecutar      # aplica (snapshot + UPDATE)
```
Parámetros: `--pais JA|JP` (obligatorio), `--ambiente prd|dev`, `--sap-amb prd|qas|dev`, `--etapa REC|ENT|AMBAS`, `--desde`, `--pedidos`, `--ejecutar`, `--detalle`, `--csv`, `--timeout`.

## Seguridad
HANA solo lectura · simulación por defecto · snapshot JSON en `snapshots/` antes de cada UPDATE · COMMIT por caso con verificación de rowcount · solo toca `CALIFICADO_x` y `ETAPA_x`.

## Instalación
1. Mantener la estructura de carpetas (rutas relativas).
2. `pip install oracledb hdbcli`; Oracle Instant Client en `C:\instantclient_21_3`; AWS CLI con acceso a Secrets Manager (us-east-1).
3. Copiar `sap_hana_credenciales.EJEMPLO.json` a `sap_hana_credenciales.json` y completar usuario/clave. **No se incluyen credenciales.**
4. VPN / red a SAP HANA (PRD `SRVSAPHANA:30241`, QAS `10.2.3.65:30441`).

## Pendientes
- La especificación original pide `ETAPA_REC/ETAPA_ENT = 'F'`; la herramienta escribe `'S'`. Confirmar con negocio.
- No implementado el cruce directo contra Salesforce que pide la especificación.
