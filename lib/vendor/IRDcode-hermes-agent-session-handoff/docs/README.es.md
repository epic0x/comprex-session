# hermes-agent-session-handoff

[![tests](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml/badge.svg)](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
[![python: 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)

<p align="right">
  <a href="../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="README.fa.md">فارسی</a>
</p>

Un **relevo de sesiones largas** para [Hermes Agent](https://github.com/NousResearch/hermes-agent):
cuando un chat se acerca al límite de tokens que lo termina, esto mide cuán cerca
está de verdad, exporta la sesión completa a disco y continúa en un chat nuevo que
**lee la transcripción del chat padre por completo** antes de hacer nada más.

Hermes compacta una sesión llena en su lugar: tu conversación se reemplaza por un
resumen y el trabajo sigue en un chat disminuido. Normalmente te das cuenta porque
el modelo empieza a volver a preguntar cosas que resolviste hace dos horas. Esto
mueve el trabajo antes de que eso pase, y recupera lo que compactaciones
anteriores ya se llevaron.

Dos scripts de Python, un plugin, cero dependencias.

---

## Instalación

Requiere Python 3.8+ y Hermes Agent. Nada más.

```bash
git clone https://github.com/IRDcode/hermes-agent-session-handoff
cd hermes-agent-session-handoff
python install.py --dry-run     # mira cada cambio primero
python install.py
```

Después **reinicia Hermes**: los plugins se descubren una vez por proceso, así que
el vigilante no está activo en un chat que ya está abierto. Comprueba qué mide:

```bash
python install.py --check
```

Para quitar todo:

```bash
python install.py --uninstall
```

Tus exportaciones en `<hermes home>/handoffs/` se quedan: son tus datos.
`config.yaml` se edita a través de `hermes config set`, nunca a mano.

## Qué se instala

| ruta | qué es |
|---|---|
| `<hermes home>/skills/productivity/long-session-handoff/` | el procedimiento que sigue el modelo, más tres scripts |
| `<hermes home>/plugins/session-weight-watch/` | el detector: un único hook `pre_llm_call` |
| `<hermes home>/runtime/session-weight-watch.json` | estado anti-insistencia y el sobrecoste de tokens aprendido |
| `<hermes home>/handoffs/` | las exportaciones y `chains.json`, que enlaza padre con hijo |

`config.yaml` gana una línea: `session-weight-watch` en `plugins.enabled`. Nada
más se toca; en particular, **tus ajustes de compresión no se cambian**. Esto
releva una sesión antes de llegar al límite; no cambia lo que pasa al llegar.

## En qué se diferencia del comportamiento por defecto

| | Hermes tal cual | con esto instalado |
|---|---|---|
| cuando la sesión se llena | se dispara la compactación; la conversación se sustituye por un resumen | te ofrece un relevo antes, con margen |
| qué sabe el chat siguiente | lo que capturó el resumen, escrito por el agente que ya estaba perdiendo el hilo | la transcripción del padre, leída completa y verificada con recuentos |
| contexto ya descartado | archivado en `state.db`, pero nadie lo vuelve a leer | recuperado en `05-dropped-context.md` |
| ¿cuán llena está, de verdad? | no se muestra por chat | `session_weight.py` imprime tokens contra el muro exacto |
| encontrar la continuación después | recorrer la lista de sesiones | `chains.json` guarda padre, hijo, el peso al migrar y si la lectura se verificó |

## La medición

```bash
python "$HERMES_HOME/skills/productivity/long-session-handoff/scripts/session_weight.py"
```

```
WINDOW
  context window   1,000,000   (source context_length_cache.yaml)
  threshold        0.50 configured -> 0.50 effective
  compression      enabled

WALL -- the token count past which this session stops growing
  500,000 tokens, then Hermes COMPACTS IN PLACE

NOW
  live rows        251   (archived on disk: 1)
  context          227,037 / 500,000  [#####.....] 45%
  token source     provider (usage delta)
  active time      1.6h   (elapsed span 1.8h, idle included)

VERDICT  STAY HERE  (below gate (45% < 62%))
```

Cada entrada lleva su fuente, así que un número equivocado se ve en lugar de pasar
en silencio. Verificado contra el propio log de Hermes: ventana de 1.000.000 con
umbral 0,50 da 500.000, y Hermes registró
`~501,079 tokens >= 500,000 threshold` al dispararse.

### Dos suelos que sorprenden

```
la compactación salta en   ventana × umbral      (con suelo en 64.000 tokens)
el proveedor rechaza en    ventana − salida reservada   (compresión desactivada)
```

Una ventana **por debajo de 512.000 compacta al 75%**, no al 50% que configuraste.
Así que una ventana de 200.000 compacta en 150.000, y una de 64.000 salta al 85%,
porque el suelo de 64.000 igualaría la ventana entera y nunca se alcanzaría.
`session_weight.py` replica ambos, y `--json` te da cada entrada.

## Cuándo se dispara

| señal | umbral |
|---|---|
| contexto frente al muro | ≥ 62% cuenta, ≥ 85% relevo, ≥ 95% actuar sin volver a preguntar |
| filas vivas (`active = 1`) | > 400 |
| llamadas a herramientas | ≥ 250 |
| tiempo de trabajo activo | > 4 h |

**Nada se ofrece por debajo del 62% del muro, pase lo que pase con lo demás.**
Filas, llamadas y horas son sustitutos de la presión de contexto, inventados para
herramientas que no podían medirlo directamente. Aquí sí se puede, así que solo
afinan la urgencia una vez que el contexto mismo dice que toca moverse.

Ese umbral no es una suposición. Al repuntuar 21 disparos reales del detector
anterior, 6 estaban por debajo del 40% del muro. El peor tenía **1.685 filas y 5,2
horas de trabajo activo mientras su contexto vivo era 157.759 de un muro de
500.000: el 32%.** Migrar ahí abandona unos 340.000 tokens de margen ya pagado.

La oferta aparece como máximo una vez por banda de escalada (200 filas vivas más,
u otro décimo del muro), con un suelo de 15 minutos, y nunca dentro de un
subagente, una ejecución de cron o un hijo delegado.

## Tres errores de medición que esta herramienta tuvo y corrigió

Dicho sin rodeos, porque una herramienta que mide debería ser honesta sobre
haberse equivocado.

**1. Contar filas en vez de contexto.** Hermes archiva en lugar de borrar: los
turnos compactados siguen en `state.db` con `active = 0, compacted = 1`. Medido en
sesiones reales, el total de filas iba de **2 a 4 veces** el conjunto vivo (el peor
caso: 3.389 en disco frente a 832 vivas). Contar el total producía todas las falsas
alarmas. Solo `active = 1` es contexto.

**2. Puntuar el tiempo transcurrido como tiempo de trabajo.** Un chat dejado
abierto toda la noche informó un intervalo de **15,98 horas** del cual un solo
hueco eran 14,43 horas de sueño: **1,55 horas** de trabajo real. El tiempo activo
es la suma de los huecos de menos de 10 minutos.

**3. Contar marcadores de compactación por subcadena.**
`content LIKE '%CONTEXT COMPACTION%'` coincide con la propia salida de herramientas
del agente en el momento en que alguien hace grep. Medido en una base de datos
real: **35 filas de herramienta** contienen esa cadena solo porque una sesión leyó
un archivo que la citaba, y una sesión puntuó 3 compactaciones sin haber sido
compactada ni una vez. Ahora se cuenta estructuralmente, desde las filas
archivadas.

**Y uno que no se resuelve del todo:** la estimación chars/4 se queda **un 28%
corta** por sí sola, porque los esquemas de herramientas viajan en cada petición y
no están ni en la base de datos ni en la lista de mensajes. Medido en vivo: el
proveedor informó **297.239** tokens de prompt donde la estimación daba **214.715**
(0,72x). La solución es restar `sessions.input_tokens / api_call_count` entre dos
turnos —el recuento exacto del propio proveedor— y aprender el sobrecoste de esa
sesión. Necesita dos turnos para aprenderlo; el primero es deliberadamente
conservador.

## El relevo en sí

```
medir  ->  preguntar  ->  exportar  ->  crear la continuación  ->  ella lee al padre
```

Un solo comando hace todo:

```bash
python "$SKILL_DIR/scripts/handoff.py" <parent_session_id> \
    --brief ".hermes/handoff/mi-proyecto-continuacion-2.md" \
    --task "el siguiente punto abierto, dicho concretamente"
```

La exportación escribe cinco archivos: cada mensaje del usuario literal y sin
duplicados, cada mensaje sustancial del asistente, la transcripción completa con
las cargas de herramientas recortadas, un índice de recuentos y —cuando la sesión
fue compactada alguna vez— los turnos que la compactación se llevó, recuperados
del disco.

La continuación se crea y se **precarga sin nadie delante**: lee la exportación y
debe responder con recuentos que coincidan con el índice. Si no coinciden, la
lectura fue parcial y el relevo no está hecho. Esa lectura ocurre en una sesión que
nadie está esperando, así que la parte cara de la migración no te cuesta tiempo de
reloj.

Después el hijo recibe el nombre de su padre, se fijan en su fila el modelo, el
proveedor, el endpoint y el presupuesto de iteraciones del padre, y se registra el
linaje. Con `--task`, continúa el trabajo por su cuenta.

`--dry-run` imprime cada paso y no cambia nada.

## Cuatro comportamientos de Hermes que vale conocer aunque no instales nada

Cada uno fue medido, no supuesto.

**`hermes sessions rename` elimina el ZERO WIDTH NON-JOINER.** El saneador de
títulos quita U+200B–U+200F, que incluye el ZWNJ, un carácter de nivel de letra en
persa, árabe y urdu. Renombrar a `تست‌های انتقال` guarda `تستهای انتقال`: una falta
de ortografía en el nombre de tu propio proyecto. Escribir `sessions.title`
directamente lo preserva.

**`-m` en `hermes chat` no persiste.** El flag aplica a ese proceso; el
`sessions.model` guardado conserva lo que resolvió el valor por defecto de la
configuración. Fíjalo escribiendo la fila y vuelve a leerla.

**`--max-turns N` congela `max_iterations = N` en la fila de la sesión.** 25 está
bien para «leer e informar» y luego deja el trabajo real sin presupuesto para
siempre. Reescríbelo después de la precarga.

**`parent_session_id` oculta una sesión de la lista.** Esa columna marca hijos que
son detalles de implementación (ejecuciones de subagentes, continuaciones de
compresión), y la consulta de listado de Hermes los filtra: **51 de 52** filas que
la llevaban eran invisibles para `hermes sessions list`. Por eso el linaje del
relevo vive en `model_config._handoff_from` y en `chains.json`, no en esa columna.

## Compatibilidad

**Versiones de Hermes.** Nada de esto parchea ni envuelve a Hermes. Lee el contrato
documentado del hook `pre_llm_call`, el esquema del propio almacén de sesiones y la
ventana que Hermes descubrió y guardó en caché. Donde hace falta un número exacto,
se toma de evidencia y no de una afirmación:

1. La ventana viene de `context_length_cache.yaml`: lo que Hermes midió sondeando
   tu endpoint.
2. El umbral de compactación se recalcula desde tu `config.yaml` con la aritmética
   de Hermes, incluidos los dos suelos.
3. Los recuentos de tokens prefieren el estimador de Hermes cuando es importable, y
   prefieren el `prompt_tokens` informado por el proveedor a cualquier estimación.

El informe nombra cada fuente, así que la desviación se ve en lugar de pasar
callada.

**Sistemas operativos.** Python puro, sin dependencias ni partes compiladas. Las
rutas pasan por `pathlib`, `HERMES_HOME` y `--profile` se respetan en todas partes,
los URI de sqlite van codificados en porcentaje (un directorio de inicio con `#`
rompe silenciosamente la forma ingenua) y cada punto de entrada fuerza UTF-8 en sus
propios flujos, así que una consola antigua de Windows no puede convertir una
exportación correcta en un traceback.

Verifícalo en tu máquina:

```bash
python tests/test_session_weight.py    # aritmética, el umbral, las tres trampas
python tests/test_handoff.py           # exportación, nombres, hook del plugin, registro de cadena
python tests/test_compat.py            # suelo de sintaxis, puntos de entrada, otros Python
```

`test_compat.py` encuentra todos los demás Python instalados en tu máquina y
vuelve a ejecutar las dos suites en cada uno.

El panorama completo está en [HOW-IT-WORKS.md](HOW-IT-WORKS.md); si algo falla, empieza por [TROUBLESHOOTING.md](TROUBLESHOOTING.md); las reglas de contribución, en [../CONTRIBUTING.md](../CONTRIBUTING.md).

## También funciona con modelos flojos

El procedimiento no asume un modelo de frontera. Todo lo que tiene que ser exacto
—medir el muro, exportar la transcripción, nombrar la continuación, fijar el
modelo, registrar la cadena— lo hacen scripts con salida impresa, no el criterio
del modelo. El trabajo del modelo es pedir permiso, leer la exportación e informar
los recuentos.

Los nombres de continuación siguen el idioma del título del padre, así que una
cadena se mantiene legible en su propia escritura:

```
Refactor auth          ->  Refactor auth (cont. 2)
ربات ثبت‌نام            ->  ربات ثبت‌نام — ادامه ۲
تحليل البيانات          ->  تحليل البيانات (الجزء ٢)
重构登录流程              ->  重构登录流程（续 2）
ログイン改修              ->  ログイン改修（続き 2）
```

## Limitaciones

- La aritmética de compactación replica Hermes 0.20.x y está verificada contra su
  propia salida de log. Una versión futura podría cambiarla; la fuente de la
  ventana en el informe es cómo te darías cuenta.
- El recuento anclado en el proveedor necesita dos turnos en una sesión para
  aprender su sobrecoste. Antes de eso la estimación se queda un 28% corta y la
  herramienta se inclina a quedarse.
- La estimación trata las imágenes con un coste fijo por imagen, igual que Hermes.
- Un relevo abre una sesión nueva, así que su caché de prompt empieza en frío. Para
  una sesión cerca del muro es un buen intercambio; sigue siendo un coste.
- La lectura de precarga cuesta un turno sin supervisión de tu propio modelo.
  `--no-kickoff` lo limita exactamente a ese turno.
- Probado en Windows con Python 3.11 y 3.14; CI ejecuta las tres suites en Linux, macOS y Windows (Python 3.8, 3.11 y 3.13), más un ciclo real de instalación y desinstalación en Linux y Windows.

## También para Claude Code

La misma idea, construida primero para Claude Code, está en
[**claude-code-session-handoff**](https://github.com/IRDcode/claude-code-session-handoff).
Allí además se diagnostica una trampa de configuración en la que
`autoCompactWindow` se recorta en silencio al techo del modelo, de forma que una
sesión configurada para un millón de tokens se compacta en 167.000.

**La versión de Hermes que ves aquí es la mejor.** Hermes archiva los turnos
compactados en lugar de descartarlos, así que este port puede recuperar contexto
ya perdido (`05-dropped-context.md`), leer los recuentos de tokens del propio
proveedor desde el almacén de sesiones y dispararse desde un hook de plugin real
en lugar de un hook de shell.

## Contribuir

Los informes de fallos son bienvenidos, especialmente «los números estaban mal en
mi configuración»: incluye la salida de
`session_weight.py --session-id <id> --json`. Si una versión de Hermes mueve la
aritmética, ese informe es el que lo arregla más rápido.

Antes de abrir un PR, ejecuta las tres suites; la lista completa está en [CONTRIBUTING.md](../CONTRIBUTING.md).

## Seguridad

[`SECURITY.md`](../SECURITY.md) documenta exactamente qué lee, qué escribe y qué
envía por red (nada). Merece un vistazo antes de instalar algo que toca tus
archivos de sesión.

## Licencia y crédito

MIT: ver [LICENSE](../LICENSE). Libre para usar, modificar y redistribuir,
incluso comercialmente. La única condición es que el aviso de copyright y el texto
de la licencia viajen con el código, de modo que un fork siga diciendo de dónde
viene.

Escrito por [IRDkiya](https://github.com/IRDcode). Sin afiliación con Nous
Research; Hermes Agent es su proyecto.
