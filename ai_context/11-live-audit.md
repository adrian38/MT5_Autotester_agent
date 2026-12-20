# Live-account audit in the embedded manager node

The executing implementation is `manager_node_runtime/live_audit.py`, loaded by
`app_ui.py` through `manager_node_lifecycle.py`. The similarly named manager
module is the reference implementation; changing only the manager does not
change this broker node.

Each audit use is identified by `audit_key`, independently from `portfolio_id`.
The same saved bundle can therefore be audited in different accounts or in
different A/M/C variants. Requests must include one exact `portfolio_type`:
`aggressive`, `balanced`, or `conservative`. The runtime never falls back to all
bundle members.

## MT5 source-history rules

- Verify login, exact server, and `terminal_info.connected` before trusting
  account history.
- `history_deals_get()` immediately after `initialize()` can return an empty or
  stale cache. Poll until a non-empty fingerprint is stable; for a genuinely
  empty account, retain every empty snapshot in diagnostics.
- A close inside the audited period can belong to a position opened before the
  period. Recover its full deal history by `position_id` before reconstructing
  trades, then retain only trades whose close falls inside the requested range.
- Persist safe diagnostics: sync snapshots, raw/market/open/close deal counts,
  missing and recovered prior opens, reconstructed trades, portfolio closures,
  and ignored foreign closures.
- Filter the account closures by `(symbol, EA_MagicNumber)` from the selected
  bundle variant before comparing them with Strategy Tester.

The 2026-08-20 verification for audit use `9` connected to MT5 profile
`MT5_IC_1`, login `52958158`, server `CapitalPointTrading-Demo`. The exact
seven-day interval contained 17 market deals, 8 in-period opens and 9 closes.
One close had an opening before the period and was recovered successfully.
Five of the nine closes matched the selected Moderate bundle signatures; four
belonged to other strategies. The corrected end-to-end run produced 39 tester
trades and 4 real-tester matches.

## Tester artifacts and logging

Source `.set` files are UTF-16. Detect their encoding, preserve it in the audit
copy, and replace `StartLots` rather than appending a second parameter. Logs
must redact both account secrets and every `Password=` value, including the log
files written internally by `run_tests.py`. The verified run created six
UTF-16 set copies with exactly one `StartLots` each and 27 log/text artifacts
with no persisted password or configured secret.

## Auditable comparison contract

The runtime persists one safe JSON row per tester trade in
`comparison_detail.operation_comparisons`. Each row contains the tester trade,
the selected real trade or nearest unused candidate, measured deltas, applied
limits, and exact reason codes. It also persists per-strategy summaries,
unmatched real operations, methodology, and aggregate drawdown validation.

`matched_trades` is the number of symbol/side/open-time aligned pairs. It is not
proof that a pair passed every check; `within_tolerance_trades` is that stricter
count. This distinction must remain visible in summaries. The manager renders
the contract on a dedicated result page. Old aggregate-only results cannot be
expanded retrospectively and must request a fresh audit instead of inventing
row detail.

## Reports and executed-lot evidence

Every completed run now persists `strategy_artifacts`. For each selected member
it records the configured portfolio lot and rereads `StartLots` from the exact
runtime `.set` copy after writing it. It also records magic, source/runtime set
filenames, trade count, History Quality, and the MT5 report filename. The
manager result page shows an explicit match/mismatch status and opens each
original MT5 report in a separate tab.

The real-account artifact is now the original HTML saved by the MT5 terminal,
not a Python reconstruction. The runtime activates Toolbox/History, invokes
the native Custom Period command, explicitly selects its custom mode (internal
index 0), writes both dates, and runs Report/HTML. It publishes
`real_account_mt5_report.html` plus MT5's companion PNG only after validating
the `client terminal` generator marker, the native title (`Trade History
Report` or the official Spanish localization `Informe del historial de
trading`), and the audited login. Export or signature failure fails the audit
instead of falling back to an invented table. Reconstructed deals remain
internal comparison diagnostics.

The node may run in an RDP session different from the console terminal used by
the MT5 Python API. Cross-session windows cannot be automated. The runtime then
opens another configured IC terminal in its own session, connects the same
account, exports the native report, and closes only the PID it launched. The
Save As edit and button are driven with direct control messages because RDP can
reject `SetForegroundWindow`. Production run `20260821_021042_643587` proved
this path through `MT5_IC_2`: 82,696 UTF-16 bytes, the `client terminal`
signature, login 52958158, custom dates 2026-08-14 through 2026-08-21, and the
native companion PNG.

Run `20260821_000733_052028` (audit use 9, aggressive) produced nine account
closures: five selected and four foreign. Its six reread lot checks matched:
BTCUSD 0.06, XAUUSD 0.03, USDJPY 0.04, XAGUSD 0.04, EURUSD 0.06, and USTEC
0.01; every MT5 report had 100% History Quality.
Those checks prove the runtime set values, not the final EA order size. Five
reports traded exactly their `StartLots`; USTEC traded 0.10 while its runtime
set contained `StartLots=0.01`. Keep `observed_trade_volumes` and
`report_volumes_match_start_lots` visible so this discrepancy cannot be hidden
behind a successful set rewrite.

`LiveAuditController.artifact_path` only serves HTML/image files from the
current run's `reports` directory. The authenticated node endpoint serves the
bytes and the manager proxies them. Never broaden it to `.set`, INI, logs, or
arbitrary runtime paths; those can contain implementation details or secrets.
## Cerrar el terminal sin matarlo

El auditor abre terminales MT5 con `initialize(login=...)`. Cerrarlos después
con `taskkill /F` mata el proceso antes de que MT5 escriba su configuración y le
**borra la sesión guardada**. El terminal vuelve a abrirse sin cuenta, y el
Strategy Tester del pipeline —que no inyecta credenciales— se queda esperando
hasta registrar `not synchronized with trade server`, no genera informe y
reintenta en bucle cada ~16 minutos.

Ocurrió el 2026-08-21. Cronología, para reconocerlo si vuelve:

| Momento | Hecho |
| --- | --- |
| 08-20 20:36 | Último informe generado con éxito (`reports/`). |
| 08-21 02:10-02:13 | Auditoría 9 sobre `MT5_IC_1`; termina matando `tester_pids` con `/T /F`. |
| 08-21 16:04 en adelante | `Tester/logs`: `not synchronized with trade server` cada ~16 min. |
| 08-22 18:33-18:53 | Discovery: 45/45 backtests sin informe, `scored=0 survivors=0`. |
| 08-23 02:48 | Los terminales colgados nunca llegan a `ShutdownTerminal=1`; la reparación aborta con `MT5_IC_1 ya esta abierta`. |

El síntoma no se parece a la causa: parece que falla el generador o MT5, y lo
que falla es la cuenta del terminal. La pista fiable es el journal del tester en
`<data_dir>\Tester\logs\<fecha>.log`, no el log del runner.

Por qué la auditoría no se notaba a sí misma: su propio `tester.ini` escribe
`[Common] Login/Password/Server` (`live_audit.py`, preparación del Strategy
Tester), así que sus backtests autorizan aunque el terminal haya perdido la
cuenta. `tester_template.ini` —el del pipeline— no tiene esa sección y depende
por completo de la cuenta recordada. Mientras siga así, cualquier cosa que
deslogee un terminal deja el pipeline a cero sin previo aviso.

Reglas:

- Todo cierre de terminal pasa por `_close_terminal_pids_gracefully`
  (WM_CLOSE, y `/F` solo para los que no obedecen tras 30 s).
- `_close_terminal_pids` es únicamente el último recurso de esa función.
  `test_no_terminal_is_ever_force_killed_outside_the_graceful_close` falla si
  vuelve a llamarse desde otro sitio.
- Recuperar un terminal ya desconectado exige loguearlo a mano: la restauración
  del auditor solo cubre los terminales que él tocó durante una ejecución.

## Cuenta final independiente del tester (2026-08-29)

La restauración recibe `restore_login`, `restore_server` y `restore_password`
desde el manager. No debe volver a usar `tester_*`: la cuenta del tester
pertenece a la prueba y puede no ser la cuenta que el operador quiere conservar
en los terminales al finalizar.

`_remember_real_account_terminal` registra todas las rutas utilizadas por la
auditoría (extracción, reporte y Strategy Tester) y deduplica la misma ruta. El `finally` recorre la lista
completa, conecta la cuenta `restore_*`, confirma login y servidor con
`account_info()`, registra una fila `terminal_restore` por ruta y solo después
reanuda el pipeline. El flujo aplica igual si falla la extracción, el reporte,
el tester o la comparación. El secreto de restauración participa en la
redacción de excepciones y nunca entra en el estado persistente del nodo.

Este runtime anuncia `capabilities.live_audit_restore_account=true`. El manager
debe rechazar la auditoría si el proceso aún cargado no publica esa capacidad;
es la barrera de compatibilidad durante un despliegue con el agente ocupado.

## Variante exacta, cinco terminales y reporte real (2026-08-29)

La variante se filtra por igualdad estricta de `variant_key`; `aggressive` no
incluye miembros balanced ni conservative. `_run_tester` registra en
`tester_execution` el modo, los sets y el pool efectivo. Con más de un worker,
el pool aplica la regla existente del multiterminal: usa hasta un perfil del
broker por set aunque su casilla individual esté desactivada. Seis sets y cinco
perfiles IC producen cinco workers; todos quedan incluidos en la restauración final.

El historial real se extrae una sola vez porque es global a la cuenta. Los
deals de la API alimentan la comparación y el HTML nativo del terminal aporta la
evidencia firmada. El fallback de exportación prueba secuencialmente otros
perfiles configurados del mismo broker; paralelizarlo duplicaría el mismo
informe sin mejorar la cobertura.

## Normalización del lote en portfolios antiguos

Desde 2026-08-21 el runtime ejecutado lee `assets/<broker>_symbol_specs.json` y
normaliza `StartLots` a `max(lot_guardado, units * volume_min)`, redondeado a
`volume_step`. Así USTEC con una unidad guardada históricamente como `0.01` se
audita a `0.10`, que es el mínimo real publicado por ICTrading. La evidencia de
la auditoría conserva ambos lotes y la regla aplicada.

## Validar cada login tester y conservar el Journal principal

El INI del runner no prueba que MT5 aceptase la cuenta en cada instalación. El
runtime valida secuencialmente todas las terminales del pool con la API MT5 y
exige login, servidor y conexión exactos antes de lanzar ningún backtest. El
resultado lo registra en `tester_execution.terminal_validations`.

El proceso embebido corre como el usuario Windows que sí puede leer los data
dirs. Toma offsets de `<data_dir>/logs/*.log` antes de validar, copia solamente
lo añadido durante la auditoría a `logs/main_journal_<terminal>.txt` al terminar
el runner y lo hace antes de la restauración final. Los secretos se redactan y
estos ficheros permanecen como diagnóstico local: `artifact_path` no debe
ampliarse para exponer logs.

## Persistencia comprobada de la cuenta final (2026-08-30)

`MetaTrader5.initialize(login=..., password=..., server=...)` solo demostraba
que la sesión en memoria estaba conectada. Una captura posterior mostró el login
correcto en el título, pero también el diálogo «Inicio de sesión» con contraseña
vacía y «Guardar contraseña» desmarcado. Por tanto, `account_info()` antes del
cierre era un falso positivo respecto de la próxima apertura.

`_persist_terminal_account` aplica ahora el contrato oficial de MT5. Cierra de
forma limpia solo los PID de la instalación afectada, la arranca con un INI
temporal `[Common]` que contiene `KeepPrivate=1`, confirma la cuenta y vuelve a
cerrarla limpiamente para que se escriba la base cifrada de cuentas. El INI se
elimina al salir. A continuación abre la instalación normalmente y llama a
`initialize(path=..., timeout=...)` sin login, servidor ni contraseña. Solo si
esa reapertura confirma login, servidor y `terminal_info.connected` se registra
`restored=true`, `password_persisted=true` y
`reopened_without_password=true`.

Si la instalación estaba abierta antes de auditar, la reapertura verificada se
deja abierta. Si la lanzó únicamente el auditor, vuelve a cerrarse limpiamente.
Un fallo en la reapertura se publica como restauración fallida y ocurre antes de
reanudar el pipeline.

La reapertura de comprobación no debe llamar a `_launch_terminal` antes de
`MetaTrader5.initialize(path=...)`: `initialize` ya arranca el ejecutable si
está cerrado. En AXI build 6182, el doble arranque produjo `terminal process
already started` en el Journal y después `(-10005, 'IPC timeout')` en los cuatro
terminales de la auditoría del 2026-09-14. El arranque manual se conserva solo
para la primera fase, porque ahí es necesario pasar el INI con `KeepPrivate=1`.

Además, esa reapertura debe pasar `login` y `server` explícitos a `initialize`,
pero nunca `password`. El INI personalizado es de solo lectura: aunque autentica
y guarda el secreto, no sustituye necesariamente el login del `common.ini`. Si
se omite también el login, MT5 reabre la cuenta auditada anterior y muestra su
diálogo de contraseña; indicar la cuenta obliga a recuperar su secreto desde
`accounts.dat` y mantiene verificable la persistencia.

## Sondeo de cuentas MT4 (2026-11-17)

El payload de `/api/v1/live-accounts/snapshot` distingue `terminal=mt4|mt5`.
MT5 sigue usando la API Python, registra las instalaciones tocadas y exige la
cuenta `restore_*`. MT4 no dispone de esa API: el runtime toma el primer perfil
activo `[MT4Terminal.N]` del broker del nodo, lo arranca con un INI temporal de
login y exporta el informe nativo de `Account History` por Win32.

Por petición del usuario, la terminal MT4 queda en la cuenta inicializada para
leer. No se añade a `real_account_terminals` y una tanda sólo MT4 no exige
`restore_*`; en una tanda mixta se restauran exclusivamente las MT5. El informe
se valida por login y por su estructura `Closed Transactions`/`Summary`, y el
estado público nunca conserva el password ni el INI temporal.

## Lote real independiente por estrategia (2026-09-14)

El contrato del auditor acepta `real_strategy_lots`, indexado por el
`candidate_id` estable de cada miembro. Ese lote se usa solo para decidir qué
cierres del historial pertenecen al portafolio; el Strategy Tester conserva el
lote efectivo derivado del portafolio y de las reglas del broker. Sin valor
explícito se usa el lote efectivo anterior para mantener compatibilidad.

El filtro se aplica después de ejecutar el tester para obtener también el
símbolo efectivo de su reporte. Así una estrategia guardada como `NAS100` puede
reconocer cierres reales `NAS100.fs`, y una estrategia ETH guardada a `0.7`
puede reconocer `0.6` cuando ese es el lote real configurado. Los artefactos
guardan `real_account_lot` y su origen junto a los lotes del portafolio y del
tester.

## Auditoría AXI p54: tolerancias y cierres solapados (2026-09-15)

Los Excel `auditor_v2_antes.xlsx` y `auditor_v2_despues.xlsx` describen la
auditoría AXI `20260915_014415_634090`, iniciada el 2026-09-14 a las 23:44 UTC
y finalizada el 2026-09-15 a la 01:47, hora peninsular. Es posterior al commit
del motor de referencia que diagnosticó el problema, pero el nodo AXI todavía
ejecutaba el fork sin portar; la fecha de las operaciones (1-4 de septiembre)
no es la fecha de ejecución de la auditoría.

La validación manual fija pisos absolutos para el precio de apertura: NAS100 y
US100 admiten ±5 unidades, y BTC admite ±10 USD. El límite configurado en puntos
puede ampliar esos pisos, nunca reducirlos. Así NAS100.fs con una diferencia de
0,66 deja de ser una falsa desviación, mientras las diferencias BTCUSD de 13,65
y 35,68 siguen fuera de tolerancia.

El reporte tester real
`audit_003_BTCUSD_H1_NEW_STRATEGIES_MIX_BTC_H1__Bitcoin_f4f272a8_g001_s004_v002.htm`
contiene dos ventas solapadas. El cierre `sl 77006.22` pertenece a la orden de
entrada 3 y el cierre `tp 76466.87` a la orden 5. El lector anterior consumía
los cierres FIFO y los cruzaba. El lector corregido extrae SL/TP de la tabla
`Órdenes` y reconstruye:

- ticket 2: 21:27:18 → 21:45:34, beneficio 75,28;
- ticket 3: 21:28:01 → 21:29:48, beneficio -17,03.

El port necesita ambas piezas: `manager_node_runtime/live_audit_price.py` para
los pisos de tolerancia, consumido por `live_audit.py`, y
`portfolio_manager/mt5_report.py` para reconstruir los cierres. Las pruebas del
nodo cubren los dos contratos con los datos observados en AXI.

## Failover del Strategy Tester sin ticks (2026-10-01)

El runner reserva el código de salida 4 para un reporte Model 4 con cero barras
y cero ticks después de sus dos intentos normales. Bajo carga paralela, un
agente local del tester puede rechazar temporalmente la autorización aunque el
mismo símbolo y perfil tengan histórico válido.

Cuando un job termina con ese código, `run_jobs_parallel` espera a que acaben
todos los workers y lo ejecuta una sola vez más, en serie, sobre el siguiente
perfil configurado. Con un único perfil se reusa ese perfil una vez ya terminada
la contención paralela. No se reintentan códigos genéricos ni fallos de terminal
ocupada. Si el failover también falla, el resultado continúa siendo fallo.

El error publicado por la auditoría resume ahora las líneas `ERROR`, el job que
falló y el failover; el inventario `PARALLEL_AFTER` permanece completo en
`runner.log`, pero ya no oculta la causa en la interfaz.

## Duplicate saved set basenames (2026-10-03)

AXI audit `20261003_130834_877490` for portfolio 106 failed after extracting
the real account with `No se encontró el set del portafolio` for
`ETHUSD.sa_H4_Client_sets_Nio_M30_Client_e333ccb6_g002_s004_v002.set`. The file
was present twice under runs `20260818_013024` and `20260818_023204`; both
copies had SHA-256 `d5358ddf...e1515b`. The saved portfolio member carried only
the basename, and the old fallback treated every result count other than one
as missing.

`manager_node_runtime/live_audit_sets.py` now accepts multiple basename matches
only when their bytes are identical, choosing the first case-insensitively
sorted path. Different contents remain a hard, explicit ambiguity error. The
embedded `manager_node_runtime/live_audit.py` calls this resolver, so this is
the path executed by the broker application rather than the manager reference.

## Símbolos sin `.sa` en Axi-US50-Live (2026-10-03)

La auditoría AXI `20261003_133402_915651` confirmó el login tester `60357303`
en `Axi-US50-Live`, pero el set importado conservaba `ForceSymbol=ETHUSD.sa`.
El runner infirió ese valor literalmente para el INI y MT5 abortó porque dicho
servidor publica `ETHUSD` sin el sufijo estándar.

`manager_node_runtime/live_audit_symbols.py` normaliza únicamente las copias
temporales usadas por la auditoría: en `Axi-US50-Live` retira un `.sa` final de
`ForceSymbol` y `Symbol`. No modifica el set fuente, otros servidores, sufijos
de futuros `.fs`, ni shares `+`. `manager_node_runtime/live_audit.py`, que es
el proceso embebido realmente ejecutado por el agente, aplica la normalización
antes de invocar `run_tests.py`.

## El tester en `Axi-US51-Live` escribe los símbolos con `.sa` (2026-10-08)

El caso inverso al anterior. La auditoría `20261008_142645_244165` usó el login
tester `60268704` en `Axi-US51-Live`, que publica el universo estándar con
sufijo. Tres sets importados llevaban `ForceSymbol` sin sufijo y MT5 abortó con
`symbol USDJPY not exist` (`shutdown with -1000012358`, terminal); el cuarto,
`ETHUSD.sa`, sí corrió. Los dos servidores conviven: la cuenta real estaba en
`Axi-US50-Live`, sin sufijo.

Por eso la auditoría cruza dos escrituras del mismo mercado y hay que tratarlas
en los dos lados:

- `broker_symbol_spellings()` indexa `assets/<broker>_assets.ini` por clave sin
  sufijo de cuenta y devuelve la escritura exacta del broker. Claves ambiguas
  —dos símbolos con la misma clave— se descartan en vez de adivinar.
  `normalize_live_audit_set_symbols()` la aplica a la copia temporal del set
  cuando el tester **no** está en un servidor sin sufijo; `Axi-US50-Live` sigue
  con el recorte de `.sa` de la nota anterior.
- `audit_symbol_key()` (sobre `normalize_set_symbol`) es la clave común a los
  dos servidores: quita sólo el sufijo de cuenta en minúsculas, así que
  `XAUUSD.sa` y `XAUUSD` emparejan mientras `SIL.NYSE` y `SIL.US-24` siguen
  siendo distintos. La usan `_match_candidates` y el filtro de cierres reales
  por `(símbolo, lote)` —`_symbols_by_strategy`, `_portfolio_trade_signatures`
  y `_filter_real_trades`—, que si no habrían descartado todos los cierres de
  la cuenta real al correr el tester en el otro servidor.

Pendiente, del mismo origen: `_broker_volume_rules()` indexa
`assets/<broker>_symbol_specs.json` por la escritura del broker (`XAUUSD.sa`) y
`_tester_lot()` la busca por el símbolo del miembro (`XAUUSD`), así que la
normalización del lote al mínimo del broker no se aplica a ningún símbolo con
sufijo. Hoy es inocuo —los mínimos AXI coinciden con los lotes guardados— pero
no está arreglado.

## Excepción `.s` para la cuenta AXI 10068103 (2026-10-15)

La auditoría `20261015_113156_663508` confirmó que el login tester `10068103`
en `Axi-US50-Demo` publica los símbolos con el sufijo `.s`. El runtime había
aplicado el universo AXI general y envió `XAUUSD.sa`, `NAS100.fs` y
`USDJPY.sa`; MT5 rechazó los tres como inexistentes.

`normalize_live_audit_set_symbols()` aplica `.s` sólo cuando coinciden a la vez
el login `10068103` y el servidor `Axi-US50-Demo`. La excepción recibe el login
desde la petición de auditoría y modifica únicamente `ForceSymbol`/`Symbol` en
la copia temporal del set. Otras cuentas del mismo servidor y la misma cuenta
en cualquier otro servidor continúan usando la normalización general.

## El servidor verificado debe viajar al lanzador (2026-11-22)

La auditoría confirmaba login y servidor en cada terminal, pero el
`terminals.ini` temporal sólo guardaba el broker. `run_tests.py` reconstruía
entonces el servidor esperado desde el universo global y descartaba las mismas
terminales que el runtime acababa de verificar. En la ejecución del 22 de
noviembre aparecieron los cuatro síntomas: IC pidió
`CapitalPointTrading-MT5-4` tras validar `CapitalPointTrading-Demo`; AXI pidió
`Axi-US51-Live` tras validar `Axi-US50-Live`; y Vantage llegó a heredar
`RoboForex-ECN` después de validar `VantageMarkets-Live 10`.

`LiveAuditTesterMixin._write_terminal_config` escribe ahora
`Multiterminal.server` con el `tester_server` de la petición ya verificada.
Ese valor tiene precedencia sobre el broker y el universo en
`_profiles_on_expected_server`; el broker sigue sirviendo para seleccionar el
pool y normalizar símbolos, pero ya no puede sustituir el servidor de la cuenta.

## El nombre del servidor puede llevar espacios (2026-11-22)

Con el servidor verificado ya viajando al lanzador, la primera auditoría de
Vantage murió igual:

```
La auditoría falló; restaurando las terminales: Strategy Tester terminó con
código 1: ERROR: ninguna terminal esta conectada a VantageMarkets-Live 10.
```

La terminal estaba exactamente ahí. Su journal lo decía:

```
'34933859': authorized on VantageMarkets-Live 10 through AS04 (ping: 31.25 ms)
```

Pero `backtest/terminal_identity.py` leía el servidor con `[^\s]+`, que corta
en el primer blanco: la guarda comparaba `VantageMarkets-Live` contra
`VantageMarkets-Live 10` y apartaba **todas** las terminales, que es el único
caso en el que el lanzador aborta en vez de avisar. Los brokers anteriores
—`Axi-US51-Live`, `CapitalPointTrading-MT5-4`, `RoboForex-ECN`— nombran de una
sola palabra y nunca lo delataron; Vantage numera con un espacio.

El servidor llega ahora hasta el punto de acceso (`through …`) o hasta el
paréntesis del ping, y `_server_name` le quita esa cola. Dos avisos:

- **Un nombre truncado no se nota**: `VantageMarkets-Live 10` y
  `VantageMarkets-Live 14` se leían iguales, así que la guarda también dejaba
  pasar la terminal equivocada. Lo que se ve en el log es el nombre ya
  recortado, no el del journal.
- `logs/` guarda además `metaeditor.log`, que no es del terminal y que, por
  empezar por letra, encabezaba el orden por nombre. `servers_seen_in_log`
  mira un solo fichero y por eso no veía ni un servidor: el aviso de
  `describe()` perdía su mejor pista. `terminal_log_files` acepta ya sólo los
  diarios `YYYYMMDD.log`.

## Estrategias de una cartera manual que operan en una MT4 (2026-12-20)

En el uso #177 (`AXI_select_mt4_ubs`, cartera manual) el Gecko (`GA_01.set`,
`manual:13`) opera en una MT4 de RoboForex con su propio login; las otras siete
estrategias, en la cuenta MT5 del uso. El uso lo declara con `mt4_strategies`
y la cuenta `mt4_login`/`mt4_server`/`mt4_password` (`_mt4_fields` en
`normalize_request`). **La cuenta del uso sigue saliendo de MT5 como siempre**
y **el tester no cambia**. El primer diseño, `source_terminal` (el uso entero
desde una MT4), se retiró el mismo día sin llegar a ejecutarse: la MT4 es de
una estrategia, no del portafolio.

`live_audit._extract_real_account`, después de MT5, llama a
`live_audit_mt4_source.extract_mt4_strategies`, que sin estrategias marcadas
devuelve `None` y no toca la MT4. Con ellas:

- rechaza el uso si el portafolio no es manual (`metrics.inputs.manual_portfolio`)
  o si la cuenta MT4 está incompleta;
- abre el primer `[MT4Terminal.N]` activo del broker con esa cuenta
  (`live_account_mt4.export_mt4_account_history`, compartido con el sondeo),
  exporta el Statement a `reports/real_account_mt4_report.html` y cierra la
  terminal. **Antes cierra cualquier MT4 abierta en esa ruta**: si es la que
  tiene al Gecko operando, la auditoría lo para;
- lee el HTML con `portfolio_manager/mt4_account_history.py`, copia idéntica
  de la del manager (comentario del `title` del ticket sin `[sl]`/`[tp]`,
  raíz del símbolo en mayúsculas, `point` sacado de los decimales del precio).

Lo publica **aparte**, en `last_payload.mt4_source` (`strategies`, cierres,
abiertas al final, `symbol_points`, login, informe nativo), no en
`real_trades`: el manager relee el informe MT5 al analizar y reescribe esa
lista. Allí se juntan y se impide que una real cruce de cuenta al emparejar
(`live_audit_mt4_trades.py` del manager). El agente anuncia
`capabilities.live_audit_mt4_strategies`, y el manager no lanza a mano un uso
con estrategias MT4 contra un agente que no la anuncie.

Un periodo sin operaciones en la MT4 no es una avería: con la tabla vacía
MT4 ignora «Guardar como informe» sin abrir diálogo, y la auditoría fallaba
con «MT4 no abrió Guardar como». `_require_operations` cuenta las filas de la
lista tras poner el periodo; con sólo la del resumen lanza `EmptyMt4History`,
y `extract_mt4_strategies` publica cero reales con `native_report.empty_period`.

Con el mismo cambio se portó del manager `LAST_DAY_MARGINS` a
`mt4_native_history_report.py`: el «To» del Custom Period de MT4 deja fuera su
propio día, y sin el margen la auditoría perdía los cierres del último día.
