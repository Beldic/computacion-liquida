# Prueba BCM entre Windows y un Mac mini

El [ensayo de cuatro nodos](anillo-0.4.md) reutiliza este protocolo y añade una ruta fija por Kali y Ubuntu. Los programas tienen identificadores y hashes distintos. Usa los valores de la guía correspondiente.

El equipo A (Windows) ejecuta dos instrucciones `PUSH` y un `YIELD`. El equipo B (Mac) recibe el bloque suspendido, verifica la cesión y ejecuta `ADD`, `STORE 0` y `HALT`. El resultado vuelve a Windows por la misma conexión. La prueba compara el hash de la generación final con el de [suma-final.snapshot.json](../examples/suma-final.snapshot.json).

## Resultado de la prueba física

El 13 de diciembre de 2026 se ejecutó el ejemplo `ejemplo-suma-2-2` en dos equipos físicos de la misma LAN con la [revisión 873264e](https://github.com/Beldic/computacion-liquida/commit/873264e7207e0f4ddefc29b9c0532966fc4497f3). Las 83 pruebas automatizadas pasaron en cada equipo antes del ensayo en red.

| Equipo | Intérprete | Operación comprobada |
|---|---|---|
| Windows | Python 3.13.5 | Suspendió el bloque con la pila `[2, 2]` en `pc = 3` y registró la cesión al Mac. |
| Mac mini | Python 3.12.1 | Reanudó en `pc = 3`, ejecutó tres instrucciones y devolvió la generación 2 con `pc = 6`, `halted = true` y `heap[0] = 4`. El trabajador indicó `reused = false`. |
| Windows | Python 3.13.5 | Recibió y verificó la generación final. Los tres archivos de esta ejecución coincidieron byte a byte con los ejemplos del repositorio. |

El historial de ambos nodos verificó los enlaces entre las generaciones 0, 1 y 2. La prueba acredita la continuidad del estado en este par de intérpretes. La coordinación de los nodos no impide que alguien reproduzca por separado una copia local del bloque.

## Preparación

Usa dos equipos de confianza de la misma LAN con Python 3.12 o posterior, soporte para TLS 1.3 y ALPN, Git y OpenSSL 3. En Windows, BCM también busca OpenSSL en Git para Windows. La biblioteca estándar de Python basta para ejecutar el proyecto desde el código fuente.

En cada máquina, clona la rama una sola vez. Si ya tienes una copia de la rama del piloto, entra en ella y comprueba la revisión con `git rev-parse HEAD`.

```sh
git clone --branch bcm/lan-pilot https://github.com/Beldic/computacion-liquida.git bcm-lan
cd bcm-lan
git rev-parse HEAD
```

En PowerShell, desde la raíz de la copia de Windows, ejecuta

```powershell
$env:PYTHONPATH = 'src'
python --version
python -m unittest discover -s tests
python -m bcm init-node .bcm/windows
```

En Terminal del Mac, desde la raíz de su copia, ejecuta

```sh
export PYTHONPATH=src
python3 --version
python3 -m unittest discover -s tests
ipconfig getifaddr en0
python3 -m bcm init-node .bcm/mac
```

Cada `init-node` crea un directorio nuevo. Conserva la huella pública de 64 caracteres que aparece en `sha256`. Las claves privadas `node.key` quedan en sus respectivos equipos. Los certificados duran 365 días. No compartas la carpeta del nodo ni la incluyas en Git.

Si el Mac usa otra interfaz, consulta su IPv4 en Ajustes del Sistema → Red. Sustituye `IP_MAC` por esa dirección en los dos equipos. Para probar en un solo ordenador, usa dos terminales, directorios de identidad distintos y `127.0.0.1`.

## Emparejamiento inicial

Compara las huellas en las pantallas de ambos equipos o mediante un canal de confianza independiente. Sustituye `HUELLA_WINDOWS` y `HUELLA_MAC` por los valores correspondientes. Se intercambian únicamente certificados públicos. La huella que introduces localmente determina qué certificado se acepta.

**Primero en el Mac**, inicia la espera de hasta 120 segundos.

```sh
python3 -m bcm pair .bcm/mac --listen IP_MAC --sha256 HUELLA_WINDOWS
```

**Después en Windows**, conecta al Mac.

```powershell
python -m bcm pair .bcm/windows --connect IP_MAC --sha256 HUELLA_MAC
```

Ambas consolas deben mostrar `peer_sha256` con la huella del otro equipo. El comando guarda `peer.crt` y se cierra. Si prefieres transferir los certificados públicos fuera de la red, copia solo el `node.crt` del otro equipo y usa `pair DIRECTORIO --certificate ARCHIVO --sha256 HUELLA_DEL_OTRO` en cada extremo. El emparejamiento no sobrescribe certificados existentes.

## Prueba de ida y vuelta

Si abres terminales nuevas, vuelve a entrar en la raíz del proyecto y establece `PYTHONPATH` como en la preparación. No repitas `init-node` ni `pair`.

**1. En el Mac**, autoriza exclusivamente la generación suspendida del ejemplo.

```sh
python3 -m bcm worker --demo --lan .bcm/mac --host IP_MAC
```

**2. En Windows**, envía el estado y espera el resultado.

```powershell
python -m bcm migrate --demo --lan .bcm/windows --host IP_MAC
python -m bcm history --inbox .bcm/windows/inbox
```

**3. Comprueba los dos registros.** En el Mac, ejecuta

```sh
python3 -m bcm history --inbox .bcm/mac/inbox
```

| Generación | Instrucciones de la etapa | PC al terminar | Estado | Hash abreviado |
|---|---|---:|---|---|
| 0 | Ninguna | 0 | Pila vacía | `ec7c266d…` |
| 1 | A ejecuta PUSH, PUSH, YIELD | 3 | Pila `[2, 2]` | `d8a29789…` |
| 2 | B ejecuta ADD, STORE, HALT | 6 | `heap[0] = 4` | `114f2b76…` |

En Windows se espera `"reference_match": true`, `"halted": true` y `"heap": {"0": 4}`. En el Mac, la primera ejecución indica `"reused": false`. Si repites los pasos 1 y 2 con los mismos nodos, B devuelve el resultado registrado con `"reused": true`. El hash final completo debe ser `114f2b76130241cb1c2a895438c2699b24df1ef67a5727613d34621ececdd7af`.

## Otros bloques y recepción continua

Para enviar snapshots sin ejecutarlos, en B usa

```sh
python3 -m bcm receive --lan .bcm/mac --host IP_MAC --inbox bcm-inbox --serve
```

En A puedes realizar varios envíos.

```powershell
python -m bcm send examples/suma-genesis.snapshot.json --lan .bcm/windows --host IP_MAC
python -m bcm send examples/suma-yield.snapshot.json --lan .bcm/windows --host IP_MAC
```

`receive --serve` acepta hasta cuatro conexiones concurrentes. Cada respuesta incluye `executed: false`. Un reenvío del mismo contenido devuelve `stored: false`. Detén el receptor con Ctrl+C antes de usar el mismo puerto para otro comando. Sin `--serve`, el receptor atiende una sola conexión. `history --inbox bcm-inbox` reconstruye los enlaces y marca como `missing` los progenitores ausentes.

Para ceder un quantum de un programa propio, revisa el documento y valida el hash con `verify` por un canal de confianza. Usa un identificador de bloque distinto para cada experimento. En B ejecuta `python3 -m bcm worker --approve HASH --lan .bcm/mac --host IP_MAC`. En A ejecuta `python -m bcm migrate --path ARCHIVO --lan .bcm/windows --host IP_MAC`. El bloque debe estar activo y sin capacidades. La ejecución se detiene en el siguiente `YIELD`, `HALT` o al agotar el quantum. La verificación de parentesco no demuestra por sí sola el cálculo de un resultado arbitrario.

## Protocolo

- **Canal.** El modo LAN exige una IPv4 numérica privada RFC 1918 o loopback. TLS 1.3 negocia la versión `BCM-WIRE/0.4` por ALPN. Cada extremo comprueba la cadena del certificado y la coincidencia exacta del certificado público del par. La identidad se vincula al certificado, de modo que un cambio de IP no exige regenerarlo.
- **Oferta.** Los controles son JSON canónico con prefijo de longitud de 4 bytes en orden de red y límite de 32 KiB. La oferta incluye el propósito, el identificador de petición, el hash del payload, el tamaño total, el SHA-256 del snapshot canónico completo y el manifiesto ordenado de hashes.
- **Fragmentos.** Tras la aceptación, cada fragmento lleva un índice de 4 bytes en orden de red y 65 536 bytes de contenido salvo el último. Se permiten índices desordenados y se rechazan repeticiones, ausencias, alteraciones y tamaños incoherentes. Límite predeterminado de 8 MiB por snapshot, ampliable hasta 16 MiB con `--max-frame-bytes` en ambos extremos. La reconstrucción se hace en memoria.
- **Almacenamiento.** B verifica el documento y publica el archivo por hash antes de confirmar `stored`. Las copias parciales no aparecen como snapshots válidos. En POSIX el directorio debe admitir enlaces físicos. Se recomienda almacenamiento local.
- **Cesión.** A registra el destino en SQLite antes de enviar `commit`. B exige que la petición, las dos identidades y el hash autorizado coincidan. Su transacción guarda el resultado antes de devolverlo en la misma sesión. A valida el parentesco y el contador de instrucciones. En la demostración también compara el hash final de referencia. El campo histórico `owner` del snapshot se conserva para mantener la identidad del ejemplo. La cesión efectiva se registra en `transfers.sqlite3`.

## Si algo falla

- Si PowerShell muestra `WinError 10061` al emparejar, comprueba la IP y el puerto, y mira si el Mac ha vuelto al indicador de Terminal con `timed out`. Si caducó la espera sin emparejar, vuelve a ejecutar `pair --listen` con los argumentos del paso inicial y conecta desde Windows en los siguientes 120 segundos. Si ambos nodos ya tienen `peer.crt`, pasa directamente a `worker` y `migrate`.
- Si se agota el tiempo de escucha, vuelve a iniciar primero el comando de B. El puerto predeterminado es TCP 7337. Puedes cambiarlo con `--port` en ambos extremos. Usa una red local de confianza y comprueba que las políticas del sistema permiten esa comunicación. No hace falta redirigir puertos del router.
- Si falla TLS, verifica las huellas, la fecha de ambos equipos y los certificados. El modo LAN no vuelve al transporte sin cifrar.
- Si se interrumpe la devolución, conserva las dos carpetas de identidad y repite la misma operación. B recupera el resultado ya confirmado. Si el proceso cae antes de confirmar la transacción, el cálculo puro puede repetirse desde el snapshot anterior.
- La coordinación depende de que ambos participantes conserven sus registros. No proporciona exclusión global ante copias independientes, pérdida de la base de datos o ejecución local con `restore` y `run`. No incluye descubrimiento automático, firma independiente de archivos ni control de efectos externos. El uso previsto es un laboratorio de dos equipos.
