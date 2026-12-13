# Computación Líquida

## Intérprete experimental del Protocolo BCM

Computación Líquida investiga un modelo en el que código, memoria y continuación forman una única entidad transmisible: el **Bloque de Cómputo-Memoria** o **BCM**.

> Concepto original y autoría: **Jordi Casado Sobrepere | Filosofía Sobreperiana**

En el **piloto físico de cuatro equipos**, Windows inició una suma, el Mac mini añadió el segundo operando, Kali sumó y Ubuntu guardó el 4 en memoria. Windows recibió y verificó el resultado. Una primera vuelta se recuperó desde el estado persistido en Kali. Otra, con un identificador nuevo, completó el recorrido en **4,711 s** sin contar el inicio de las sesiones SSH. Es una medición individual.

**[Resultados, trazas y reproducción del anillo](docs/anillo-0.4.md)** · [Coordinador](examples/anillo/probar.py) · [Cinco estados de la vuelta continua](examples/anillo/v2/)

Para ensayarlo en una sola máquina con Python 3.12 o posterior y OpenSSL, ejecuta desde la raíz del proyecto

```sh
python examples/anillo/probar.py --local --vuelta
python examples/anillo/probar.py --local --simular-corte
```

La versión experimental **0.4.0a1** permite suspender un bloque en el equipo A, ceder un quantum al equipo B y recuperar su siguiente generación. El anillo encadena esas cesiones por parejas. En el ejemplo original de dos nodos, A se detiene en `YIELD` con la pila `[2, 2]`. B continúa desde `pc = 3` y devuelve `heap[0] = 4`.

**[Resultado de la prueba física entre Windows y Mac mini](docs/lan-0.4.md#resultado-de-la-prueba-física)** · [Cómo reproducirla](docs/lan-0.4.md#preparación) · [Formato de transporte y garantías](docs/lan-0.4.md#protocolo)

El transporte de loopback BCM-WIRE/0.2 sigue siendo el predeterminado para `send` y `receive`. El transporte BCM-WIRE/0.4 requiere dos identidades emparejadas y una IP privada explícita para salir del equipo. No se necesita un servidor externo.

La fundamentación completa se encuentra en [docs/computacion-liquida.md](docs/computacion-liquida.md), la semántica ejecutable en [docs/isa-0.1.md](docs/isa-0.1.md), el formato genealógico en [docs/snapshots-0.1.md](docs/snapshots-0.1.md) y el protocolo local original en [docs/wire-0.2.md](docs/wire-0.2.md).

## Estado actual

El núcleo implementa:

- bloque compuesto por código, estado, límites y capacidades;
- pila, heap, registros y contador de programa;
- trece instrucciones: `PUSH`, `POP`, `DUP`, `LOAD`, `STORE`, `ADD`, `SUB`, `MUL`, `DIV`, `JMP`, `JZ`, `YIELD` y `HALT`;
- ejecución atómica entre instrucciones;
- quantum configurable;
- techo innegociable de 10.000 instrucciones por quantum;
- enteros limitados a 4096 bits de magnitud;
- resultados aritméticos fuera de cuota rechazados antes de modificar el estado;
- caída fuera del código convertida en `ExecutionError` controlado;
- suspensión mediante `YIELD` y reanudación local;
- validación de instrucciones, saltos, memoria y recursos;
- JSON canónico BCM con UTF-8, Unicode NFC y claves ordenadas;
- rechazo de claves duplicadas, coma flotante y valores no canónicos;
- snapshots inmutables con hashes SHA-256;
- genealogía mediante `generation` y `parent_hash`;
- congelación, verificación y restauración desde la CLI;
- framing TCP con longitud explícita en orden de red;
- transferencia local por loopback y modo LAN opcional con TLS 1.3 mutuo;
- manifiesto, fragmentos de 64 KiB, verificación por fragmento y del documento completo;
- recepción continua opcional con hasta cuatro clientes simultáneos;
- registro verificable de generaciones y detección de progenitores ausentes;
- cesión explícita por hash, persistencia de la decisión y recuperación de resultados;
- límite predeterminado de 8 MiB y tiempos de espera finitos;
- mensajes `snapshot`, `accepted` y `rejected` con correlación;
- almacenamiento idempotente dirigido por `content_hash`;
- separación estricta entre recepción y ejecución;
- interfaz de consola;
- pruebas unitarias con la biblioteca estándar.

## Instalación para desarrollo

Se requiere Python 3.12 o posterior.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

## Primeros comandos

Inspeccionar el bloque de ejemplo:

```bash
bcm inspect examples/suma.json
```

Ejecutar solamente hasta el primer `YIELD`:

```bash
bcm run examples/suma.json
```

Reanudar automáticamente hasta `HALT`:

```bash
bcm run examples/suma.json --until-halt
```

También puede usarse el módulo directamente:

```bash
python -m bcm run examples/suma.json --until-halt
```

El resultado final del ejemplo debe contener:

```json
{
  "heap": {
    "0": 4
  }
}
```

## Crear una genealogía

Congelar el estado inicial como generación cero:

```bash
bcm checkpoint examples/suma.json \
  -o /tmp/suma-genesis.snapshot.json
```

Ejecutar hasta `YIELD` y guardar el bloque mutable resultante:

```bash
bcm run examples/suma.json \
  --output-block /tmp/suma-yield.block.json
```

Crear la generación uno enlazada con su progenitora:

```bash
bcm checkpoint /tmp/suma-yield.block.json \
  --parent /tmp/suma-genesis.snapshot.json \
  -o /tmp/suma-yield.snapshot.json
```

Verificar contenido y filiación:

```bash
bcm verify /tmp/suma-yield.snapshot.json \
  --parent /tmp/suma-genesis.snapshot.json
```

Restaurar el bloque para continuar su ejecución:

```bash
bcm restore /tmp/suma-yield.snapshot.json \
  -o /tmp/suma-restored.block.json
```

Los archivos `suma-genesis.snapshot.json`, `suma-yield.snapshot.json` y `suma-final.snapshot.json` incluidos en `examples/` forman una genealogía completa y verificable.

## Transferir entre dos procesos

En una primera terminal WSL, iniciar un receptor para una única transferencia:

```bash
mkdir -p /tmp/bcm-inbox
bcm receive --inbox /tmp/bcm-inbox
```

En una segunda terminal WSL, enviar un snapshot:

```bash
bcm send examples/suma-yield.snapshot.json
```

El receptor valida el frame, el esquema y el hash antes de escribir un archivo con esta forma:

```text
/tmp/bcm-inbox/<content_hash>.snapshot.json
```

Enviar de nuevo el mismo snapshot es una operación idempotente: se acepta, pero la respuesta contiene `"stored": false` porque el contenido ya existe.

El receptor termina después de una conexión salvo que se indique `--serve`. El comando `receive` nunca ejecuta el bloque. Para interpretarlo hay que restaurarlo expresamente:

```bash
bcm restore /tmp/bcm-inbox/<content_hash>.snapshot.json \
  -o /tmp/bcm-restored.json
bcm run /tmp/bcm-restored.json --until-halt
```

## Pruebas

Después de la instalación editable:

```bash
python -m unittest discover -s tests -v
```

Sin instalar el paquete:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Estructura

```text
computacion-liquida/
├── src/bcm/          Núcleo del intérprete
├── tests/            Pruebas unitarias
├── examples/         Bloques BCM ejecutables
└── docs/             Fundamentos, protocolos y ensayos físicos
```

## Frontera de seguridad

El intérprete nunca usa `eval`, `exec` ni `pickle` con el documento BCM. El código recibido se representa exclusivamente mediante un conjunto cerrado de opcodes y operandos validados. Los límites del bloque solo pueden restringir los techos de recursos fijados por BCM, no elevarlos.

Esta versión está destinada a una LAN de laboratorio. `receive` solo almacena. Para ejecutar un quantum, `worker` exige la huella exacta del snapshot autorizado o la opción `--demo` y un mensaje `commit` del nodo emparejado. Los registros de cesión solo coordinan a los dos participantes que conservan sus directorios de identidad. El intérprete local permite estudiar y reproducir copias de un bloque al margen de esa coordinación.

## Próximos hitos

- Firmas de snapshots verificables fuera de la sesión TLS y políticas de capacidades.
- Generalización del anillo fijo a otras rutas y recuperación ante pérdida de un registro.
- Descubrimiento y planificación de trabajo dentro de una LAN de laboratorio.

## Licencia

Pendiente de decisión. La ausencia de una licencia explícita no concede permisos de copia, modificación o redistribución.
