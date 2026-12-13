# Un bloque, cuatro equipos y cinco estados

El 13 de diciembre de 2026 se ejecutó una suma distribuida en una LAN física con el intérprete de la [revisión efce806](https://github.com/Beldic/computacion-liquida/commit/efce80680879d8ecc7fbebf20829ba2f7983e962) de `bcm/lan-pilot`. La primera vuelta se completó después de recuperar el bloque desde el disco del tercer nodo. Una segunda vuelta independiente duró **4,711 segundos** y terminó sin interrupciones. En ambas, Windows validó la cadena completa y el resultado `heap[0] = 4`.

[Reproducir sin red](#reproducción-en-un-equipo) · [Preparar la LAN](#preparación-de-la-lan) · [Recuperar B3](#recuperación-desde-kali) · [Alcance](#qué-demuestra-la-prueba)

## Qué viaja

Un *snapshot* contiene el programa BCM, el estado de su máquina virtual y los datos que lo enlazan con su progenitor. B0 es el programa antes de ejecutarse. En cada etapa un equipo ejecuta dos instrucciones. `YIELD` suspende la ejecución y deja el contador de programa (PC) apuntando a la siguiente instrucción. `HALT` la termina.

```mermaid
flowchart LR
    A["A · Windows"] -->|"B1 · pila [2]"| B["B · Mac mini"]
    B -->|"B2 · pila [2, 2]"| C["C · Kali"]
    C -->|"B3 · pila [4]"| D["D · Ubuntu"]
    D -->|"B3 y B4 · memoria[0] = 4"| A
```

Las flechas representan el avance del cálculo. Cada trabajador devuelve además su resultado al cedente en la misma conexión. El último enlace entrega B3 y B4 a Windows para que pueda validar la filiación desde B2. El retorno no ejecuta instrucciones ni crea B5.

| Estado | Equipo e intérprete durante el ensayo | Instrucciones | PC | Pila | Memoria | ¿Terminado? |
|---|---|---|---:|---|---|---|
| B0 | A · Windows, Python 3.13.5 | Ninguna | 0 | `[]` | `{}` | No |
| B1 | A · Windows | `PUSH 2`, `YIELD` | 2 | `[2]` | `{}` | No |
| B2 | B · Mac mini, Python 3.12.1 | `PUSH 2`, `YIELD` | 4 | `[2, 2]` | `{}` | No |
| B3 | C · Kali Rolling, Python 3.11.9 | `ADD`, `YIELD` | 6 | `[4]` | `{}` | No |
| B4 | D · Ubuntu 26.04 LTS, Python 3.14.4 | `STORE 0`, `HALT` | 8 | `[]` | `{0: 4}` | Sí |

Las 83 pruebas existentes antes del ensayo pasaron en cada equipo. Kali ejecutó el código desde `src` con Python 3.11.9, por debajo del mínimo declarado. Para reproducir la prueba se recomienda respetar el requisito del paquete, Python 3.12 o posterior. Se añadieron pruebas de regresión después del ensayo físico.

## Registro de las dos vueltas

Las horas se refieren al reloj de Windows en España peninsular. Los enlaces apuntan a los archivos de estado recibidos o generados por A. Antes de publicarlos se reprodujeron los dos programas y se comparó cada documento canónico byte a byte.

| Etapa | [v1 · recuperación](../examples/anillo/v1/) | [v2 · vuelta continua](../examples/anillo/v2/) |
|---|---|---|
| B0 | `f5c4f4fbd5d7` | `f33ff2695f0c` |
| B1 | `6372fbecbbb4` | `1680cb66cc1d` |
| B2 | `36f45da56caa` | `b797c147a771` |
| B3 | `6434863e1535` | `4db386555582` |
| B4 | [`70ab2ff06d9f`](../examples/anillo/v1/70ab2ff06d9ff37079db8799684c7bdd8880d247e1cf9dfb511649149c06f8df.snapshot.json) | [`ad0b7801f07d`](../examples/anillo/v2/ad0b7801f07d3947b49804ae5445561a108742418deba9f0c8976745fc80a16c.snapshot.json) |

Cada celda muestra los primeros 12 caracteres de `content_hash`. El nombre del archivo incluye el SHA-256 completo del *payload* canónico. Ese valor difiere de la suma de comprobación del archivo entero. Las huellas de esta tabla identifican estados de cálculo y son independientes de los certificados de los equipos.

### Primera vuelta · anillo-suma-4-v1

- A las 18:18:39 Windows produjo B1. Un segundo después el Mac había producido B2 y Kali había calculado B3. Ambos indicaron ejecución nueva.
- Ubuntu esperaba que Kali iniciara la conexión. La espera de 45 segundos se agotó a las 18:19:24. Se desconoce la causa de red. Al repetir desde A, el receptor de un solo uso del Mac ya había terminado y la conexión fue rechazada.
- A las 18:23:05 se inició la recuperación. A comprobó B0, B1 y B2. C recuperó B3 del disco y verificó su enlace con B2. Esta vez Ubuntu inició la conexión TCP a Kali. El bloque siguió viajando de C a D.
- A las 18:23:26 D había ejecutado las dos últimas instrucciones y A había validado B3 y B4. Los cuatro enlaces TLS se completaron en dos etapas separadas por una intervención del operador.

### Segunda vuelta · anillo-suma-4-v2

Se cambió el identificador del bloque conservando el programa y sus límites. Así, los registros de cesión de la primera vuelta no podían satisfacer la segunda. El Mac indicó `reused = false` y Kali y Ubuntu comunicaron ejecución nueva.

La vuelta transcurrió entre las 18:26:08 y las 18:26:12. El reloj monotónico del coordinador registró **4,711 s** desde la configuración de los participantes hasta la verificación final, incluidos el establecimiento de los enlaces BCM, el cálculo, la persistencia, los acuses y el cierre de los procesos. Quedaron fuera el inicio de sesión SSH y la espera de la confirmación del operador. Es una observación individual. Harían falta más muestras y una referencia local comparable para estimar rendimiento.

## Cómo se conectan

| Datos | Quién inicia TCP | Dónde escucha el otro extremo | Operación |
|---|---|---|---|
| A → B | A | B · 7337 | B recibe B1 y devuelve B2 |
| B → C | B | C · 7341 | C recibe B2 y devuelve B3 |
| C → D | D | C · 7342 | D recibe B3 y devuelve B4 |
| D → A | A | D · 7343 | D entrega B3 y B4 para la verificación final |

El coordinador usa SSH para iniciar procesos y pasar mensajes de control a C y D. Durante el ensayo se operó B mediante su terminal por VNC. Los cuatro enlaces de datos usaron [BCM-WIRE/0.4](lan-0.4.md#protocolo) con TLS 1.3 mutuo. Cada enlace tiene su propio par de identidades. En C → D se invierte únicamente la apertura TCP. D sigue siendo el trabajador y el servidor TLS.

El [coordinador publicado](../examples/anillo/probar.py) y el [proceso de nodo](../examples/anillo/nodo.py) adaptan el prototipo del ensayo. La versión pública obtiene las direcciones de un fichero local, ejecuta el código del clon de cada equipo y compara la revisión Git y los fuentes Python de los participantes por SSH. Se separó el emparejamiento manual de la ejecución. El prototipo podía recoger comprobantes por SSH si fallaba el último enlace y calificaba esa situación de parcial. Ambas vueltas físicas devolvieron los estados mediante BCM. La versión publicada solo acepta el retorno directo por BCM y se detiene ante un fallo.

## Reproducción en un equipo

Desde la raíz del proyecto, con Python 3.12 o posterior y OpenSSL disponible, ejecuta los siguientes comandos. En sistemas donde el ejecutable se llama `python3`, sustituye `python` por `python3`. La comprobación de archivos funciona sin OpenSSL externo y sin conexión de red.

```sh
python examples/anillo/probar.py --verificar examples/anillo/v1
python examples/anillo/probar.py --verificar examples/anillo/v2 --vuelta
python examples/anillo/probar.py --local --vuelta
python examples/anillo/probar.py --local --simular-corte
```

- `--verificar` exige exactamente los cinco estados de la variante seleccionada. Recalcula sus hashes, comprueba los cuatro enlaces de parentesco, `HALT` y la memoria final.
- `--local` ejecuta A y tres subprocesos en loopback con puertos efímeros y directorios temporales. La salida final debe incluir `OK LOCAL` y `memoria[0]=4`.
- `--simular-corte` finaliza los procesos después de guardar B3 y vuelve a iniciar C y D desde sus archivos. Reproduce el punto de recuperación y evita depender del fallo de red original.
- `--vuelta` selecciona v2. Cada variante tiene un identificador fijo. Repetirla con los mismos registros persistentes puede devolver un resultado ya guardado.

Para ejecutar la batería completa desde la raíz en PowerShell

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
```

En una terminal POSIX

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

[Las pruebas de regresión](../tests/test_anillo.py) vuelven a ejecutar cada transición de las dos trazas y comprueban también errores, continuación desde disco y vuelta completa.

## Preparación de la LAN

Trabaja en una LAN privada de confianza con cuatro IPv4 distintas, Git, Python con TLS 1.3 y ALPN, OpenSSL y OpenSSH. En Windows, BCM también busca OpenSSL en Git para Windows. El piloto utiliza cuentas ordinarias. No requiere privilegios administrativos, cambios del cortafuegos ni redirecciones en el router.

En una instalación nueva, clona la rama en cada equipo. Los procesos iniciados por SSH esperan la copia en `~/bcm-lan` y `python3` disponible en su entorno. Si ya hay un clon, conserva sus datos locales y comprueba la revisión antes de actualizarlo.

```sh
git clone --branch bcm/lan-pilot https://github.com/Beldic/computacion-liquida.git bcm-lan
cd bcm-lan
git rev-parse HEAD
```

Utiliza la misma revisión en los cuatro equipos. Ejecuta las pruebas anteriores. En A y en B manual crea el fichero privado `.bcm/red.json` dentro del clon, sustituyendo las cuatro direcciones **de ejemplo** por las de tu laboratorio. El fichero solo admite estas cuatro propiedades.

```json
{
  "A": "10.20.30.11",
  "B": "10.20.30.12",
  "C": "10.20.30.13",
  "D": "10.20.30.14"
}
```

A debe poder acceder por SSH a C y D. Comprueba previamente sus claves de host por un canal de confianza. El coordinador exige hosts conocidos. Resuelve la cuenta en la configuración local de OpenSSH o añade `--usuario USUARIO_SSH` al comando de A si el usuario es el mismo en ambos equipos. Introduce cualquier contraseña únicamente en la consola de OpenSSH.

### Opción 1 · Mac operado por terminal o VNC

Prepara A y B una sola vez siguiendo el [emparejamiento Windows–Mac](lan-0.4.md#preparación) con `.bcm/windows` y `.bcm/mac`. Los pares ya establecidos se conservan. A continuación prepara B y C. Si ya tienen `.bcm/ring-bc/peer.crt` y has comprobado las identidades, omite el emparejamiento.

En B y C, desde la raíz del clon, genera la identidad únicamente cuando todavía no exista el directorio correspondiente.

```sh
export PYTHONPATH=src
python3 -m bcm init-node .bcm/ring-bc
```

Anota la huella pública impresa en cada equipo. Comprueba ambas por un canal independiente. Sustituye `IP_C`, `HUELLA_B` y `HUELLA_C` por los valores de este enlace. Primero, en C

```sh
python3 -m bcm pair .bcm/ring-bc --listen IP_C --port 7340 --sha256 HUELLA_B
```

En los siguientes 120 segundos, en B

```sh
python3 -m bcm pair .bcm/ring-bc --connect IP_C --port 7340 --sha256 HUELLA_C
```

El puerto 7340 solo interviene en ese emparejamiento. A coordina el intercambio de certificados públicos para C–D y D–A a través de las sesiones SSH autenticadas. Los certificados ya registrados deben coincidir.

**1. En A**, arranca la vuelta continua y espera el aviso para iniciar B.

```powershell
python examples/anillo/probar.py --lan .bcm/red.json --vuelta
```

**2. En B**, inicia el receptor de una sola vuelta.

```sh
python3 examples/anillo/nodo.py B --manual .bcm/red.json --vuelta
```

**3. En A**, pulsa Intro en los 60 segundos siguientes al aviso de B. El coordinador comprueba B0–B4 y muestra `OK LAN`. B informa de si utilizó un resultado ya registrado. Para elegir v1, omite `--vuelta` en ambos equipos.

### Opción 2 · Los tres participantes con SSH

Si A ya dispone de acceso SSH verificado a B, C y D, el coordinador puede iniciar los tres procesos y distribuir los certificados públicos entre los pares. En este modo basta con el fichero de direcciones en A. El siguiente comando selecciona v2.

```powershell
python examples/anillo/probar.py --lan .bcm/red.json --mac-ssh --vuelta
```

### Recuperación desde Kali

Conserva las carpetas de identidad, las bases de datos y los estados. A muestra la ruta de su carpeta `estados` al comenzar. Si A tiene B0–B2 y C ya guardó B2 y B3, sustituye `RUTA_ESTADOS` por esa carpeta de A. Para v1 ejecuta

```powershell
python examples/anillo/probar.py --lan .bcm/red.json --reanudar RUTA_ESTADOS
```

Añade `--vuelta` si la interrupción afectó a v2. La recuperación no necesita que B esté activo. A comprueba el historial previo y crea otra carpeta de resultados. C verifica B3 contra B2 y cede B3 a D. La última transmisión permite que A compruebe todos los estados. La salida distingue la recuperación de una vuelta continua. Si falta B3 en C, resuelve el fallo y repite desde A con los mismos pares y la misma variante.

## Diagnóstico y datos locales

| Síntoma | Comprobación |
|---|---|
| Conexión rechazada en 7337 | El receptor de B atiende una sola conexión. Reinícialo para una nueva vuelta y selecciona la misma variante en A y B. |
| Espera agotada en C–D | D debe iniciar TCP hacia C en 7342. Revisa las direcciones y la conectividad autorizada de la LAN. |
| SSH no reconoce al equipo o cambia una huella | Detén la prueba y verifica la identidad en el propio equipo antes de continuar. |
| El proceso no encuentra el proyecto | Comprueba `~/bcm-lan`, el intérprete y el commit de los nodos remotos. |
| Resultado reutilizado | El identificador y generación ya tenían una decisión persistida. Conserva los registros para poder distinguir reintentos de ejecuciones nuevas. |
| Verificación fallida | Comprueba la variante, las cinco generaciones, sus nombres por hash y el contenido. No completes la genealogía mezclando estados de v1 y v2. |

Cada equipo guarda sus identidades y registros en `.bcm/`. A usa `windows` y `ring-da`, B usa `mac` y `ring-bc`, C usa `ring-bc` y `ring-cd`, D usa `ring-cd` y `ring-da`. Las claves privadas permanecen en el equipo que las generó. No publiques directorios de identidad, certificados, credenciales, configuraciones de red, registros de terminal ni bases de datos de cesión. Los archivos públicos de esta demostración contienen exclusivamente los dos ejemplos aritméticos.

## Qué demuestra la prueba

La prueba verifica la continuidad de un bloque de la máquina virtual BCM entre cuatro intérpretes, su recuperación desde un estado persistido y el resultado de un programa determinista conocido. En este ejemplo, `work` autoriza una entrada exacta por hash y exige el compromiso del cedente. El límite de transporte de cada estado es 65 536 bytes. La verificación de todos los hashes permite contrastar los resultados con la ejecución local de referencia.

La ruta está fijada por el coordinador. Cada par conserva su propio registro. Quedan fuera del alcance el descubrimiento automático, la exclusión global de copias, la recuperación tras perder los registros, el consenso distribuido y la migración de procesos nativos del sistema operativo. Los archivos publicados permiten reproducir el cálculo. Por sí solos no certifican la identidad física de los equipos ni la duración de la prueba.
