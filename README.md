# ubuntu-iphone-suite <img src="assets/icons/herdr-pocket-512.png" align="right" height="108" alt="Logotipo de ubuntu-iphone-suite" />

**Plano de control local, instrumentación CoreDevice en espacio de usuario y aplicaciones web aisladas entre Ubuntu y iOS.**

<!-- badges: start -->
[![CI](https://github.com/f-slg/ubuntu-iphone-suite/actions/workflows/ci.yml/badge.svg)](https://github.com/f-slg/ubuntu-iphone-suite/actions/workflows/ci.yml)
[![Ubuntu 24.04 | 26.04](https://img.shields.io/badge/Ubuntu-24.04%20%7C%2026.04-0F2233.svg)](https://ubuntu.com/)
[![iOS 17–27+](https://img.shields.io/badge/iOS-17%20a%2027%2B-0F2233.svg)](https://developer.apple.com/documentation/coredevice)
[![CoreDevice RSD](https://img.shields.io/badge/transporte-Userspace%20RSD-2a78d6.svg)](#emparejamiento-de-coredevice-sin-privilegios)
[![FHIR R4](https://img.shields.io/badge/HL7-FHIR%20R4-0F2233.svg)](https://hl7.org/fhir/R4/)
[![Licencia MIT](https://img.shields.io/badge/licencia-MIT-blue.svg)](LICENSE)
<!-- badges: end -->

**ubuntu-iphone-suite** integra una estación de trabajo Ubuntu con un dispositivo
iOS mediante dos planos complementarios: un conjunto de servicios HTTP y
WebSocket gestionados por `systemd --user` que se aprovisionan en el iPhone como
aplicaciones a pantalla completa (`com.apple.webClip.managed`), y un canal de
instrumentación hacia `CoreDevice` y `DVTInstruments` sobre túneles `RemotePairing`
en espacio de usuario, sin requerir `root` ni demonios privilegiados en el anfitrión.

El sistema cubre supervisión remota de sesiones de terminal (**Herdr**),
conducción de presentaciones **Quarto RevealJS** con votación por QR, edición
remota del árbol de repositorios Git mediante `code-server`, ejecución aislada
de guiones de **R** con captura gráfica a 200 DPI, transferencia directa de
archivos y portapapeles entre ambos sistemas, telemetría del anfitrión Linux,
inspección de recursos **HL7 FHIR R4**, simulación geoespacial sobre red vial y
transmisión interactiva de pantalla y audio HEVC/AAC-ELD desde iOS hacia el
escritorio GNOME.

Todos los procesos operan bajo el identificador del usuario local y comparten un
único material criptográfico generado en el primer arranque. El acceso puede
limitarse a la red de área local o extenderse sobre una interfaz WireGuard
punto a punto (**Tailscale**, `100.64.0.0/10`) sin abrir puertos en el
encaminador doméstico.

[Arquitectura](#arquitectura-y-planos-de-transporte) ·
[Componentes](#componentes-y-puertos) ·
[Protocolos y diseño](#decisiones-de-diseño-y-protocolos) ·
[Instalación](#instalación) ·
[Emparejamiento iOS](#emparejamiento-de-coredevice-sin-privilegios) ·
[Seguridad y límites](#modelo-de-seguridad-alcance-y-límites)

```mermaid
flowchart TB
    accTitle: Arquitectura general y planos de transporte de ubuntu-iphone-suite
    accDescr: Separa el plano de aplicaciones web sobre HTTP y WebSocket del plano de instrumentacion CoreDevice sobre tuneles RemotePairing en espacio de usuario.
    subgraph IPHONE["Dispositivo iOS (LAN RFC 1918 o Tailscale 100.64.0.0/10)"]
        direction TB
        WEBCLIPS["7 WebClips en SpringBoard<br/>Ejecución standalone sin cromo de Safari"]
        COREDEV["Subsistemas iOS<br/>RemotePairing · DVTInstruments · dtremotedisplayd"]
    end

    subgraph UBUNTU["Estación Ubuntu (Espacio de usuario · systemd --user)"]
        direction TB
        subgraph SERVICIOS["Plano de servicios web y WebSocket"]
            HP["herdr-pocket.service<br/>0.0.0.0:8788 · FastAPI"]
            VS["vscode-mobile.service<br/>0.0.0.0:8795 · code-server"]
            UPS["ubuntu-pocket-suite.service<br/>0.0.0.0:8796 · FastAPI"]
            GPSWEB["ios-gps-map.service<br/>0.0.0.0:8765 · FastAPI + MapLibre"]
        end

        subgraph RECURSOS["Subsistemas locales del anfitrión"]
            HERDR["CLI hc · Sesiones PTY<br/>Quarto RevealJS"]
            RPROC["Rscript --vanilla<br/>Dispositivo PNG 200 DPI"]
            HOST["PipeWire wpctl · loginctl<br/>D-Bus GNOME · Portapapeles X11/Wayland"]
            STORAGE["~/UbuntuDrop · Árbol Git local<br/>Muestras FHIR R4 (solo lectura)"]
        end

        subgraph TUNELES["Plano de instrumentación iOS (pymobiledevice3 userspace)"]
            GPSTUN["UserspaceRsdTunnel<br/>LocationSimulation + latido 7 s"]
            MIRROR["core-device display serve-web<br/>127.0.0.1:8790 · RTP/HEVC + IndigoHID"]
        end
    end

    WEBCLIPS <-->|"HTTP / WS + Cookie HMAC"| HP
    WEBCLIPS <-->|"HTTP / WS + Argon2 Cookie"| VS
    WEBCLIPS <-->|"HTTP / WS + Cookie HMAC"| UPS
    WEBCLIPS <-->|"HTTP / WS + Cookie HMAC"| GPSWEB

    HP <--> HERDR
    VS <--> STORAGE
    UPS <--> RPROC
    UPS <--> HOST
    UPS <--> STORAGE
    GPSWEB <--> GPSTUN

    GPSTUN <-->|"TCP/IPv6 RSD sin root (Wi-Fi o USB)"| COREDEV
    MIRROR <-->|"UDP RTP/HEVC + AAC-ELD + Pasteboard"| COREDEV
```

## Componentes y puertos

La suite divide las responsabilidades en cuatro demonios persistentes bajo
`systemd --user` y un servicio bajo demanda para la captura de pantalla del
iPhone, evitando acoplar el fallo o reinicio de un subsistema con el resto.

| Unidad o módulo | Dirección y puerto | Ruta en iOS | Función técnica |
|---|---|---|---|
| **`herdr-pocket.service`** | `0.0.0.0:8788` | `/` | Pasarela hacia el binario `hc` (lectura de búfer PTY sin secuencias ANSI, inyección de texto y teclas, `git diff`), sincronización WebSocket con visor RevealJS (`/projector`), encuestas públicas (`/vote`) y emisor del perfil XML `/instalar-apps.mobileconfig`. |
| **`vscode-mobile.service`** | `0.0.0.0:8795` | `/` | Instancia autónoma de `code-server` sobre HTTP con persistencia de sesión por cookie firmada (90 días), detección recursiva de subcarpetas Git y reutilización del directorio local `~/.vscode/extensions`. |
| **`ubuntu-pocket-suite.service`** | `0.0.0.0:8796` | `/drop` | Recepción multiparte por bloques hacia `~/UbuntuDrop/Recibidos`, descarga confinada de directorios de usuario e intercambio con la selección primaria del portapapeles gráfico. |
| **`ubuntu-pocket-suite.service`** | `0.0.0.0:8796` | `/r` | Evaluación de expresiones R en subprocesos efímeros `Rscript --vanilla`, captura automática de múltiples páginas gráficas en PNG (`1560 x 1080`, 200 DPI) y retorno de salida estándar y diagnósticos. |
| **`ubuntu-pocket-suite.service`** | `0.0.0.0:8796` | `/deck` | Difusión periódica (`1.6 s`) de contadores `psutil` (CPU, memoria virtual, E/S de red, sensores térmicos, procesos por UID) y despacho de órdenes hacia `wpctl`, `loginctl` y `org.gnome.ScreenSaver`. |
| **`ubuntu-pocket-suite.service`** | `0.0.0.0:8796` | `/fhir` | Cliente intermediario HTTP para servidores **HL7 FHIR R4** (evita restricciones CORS en WebKit), extractor de codificaciones clínicas, lector sin escritura de recursos JSON locales y comprobador estructural R4. |
| **`ios-gps-map.service`** | `0.0.0.0:8765` | `/` | Motor cartográfico 3D (**MapLibre GL**), cálculo de rutas viales (**OSRM**) y geocodificación (**Photon**) conectado al servicio DVT `LocationSimulation`. Exime de PIN a `127.0.0.1` y lo exige en interfaces de red. |
| **`iphone-mirror` (bajo demanda)** | `127.0.0.1:8790` | Solo escritorio | Desempaquetado RFC 7798 RTP/HEVC hacia WebCodecs en navegador local, decodificación de audio AAC-ELD a PCM 48 kHz estéreo, inyección táctil/teclado vía `IndigoHID` y sincronización de `PasteboardService`. |

## Decisiones de diseño y protocolos

### 1. Autenticación compartida y aprovisionamiento iOS (`.mobileconfig`)

En lugar de instalar siete accesos manuales desde Safari —donde iOS suele
degradar íconos SVG a capturas en miniatura o perder parámetros de consulta—, el
servicio `herdr-pocket` construye dinámicamente un perfil de configuración XML
(`Content-Type: application/x-apple-aspen-config`) con siete cargas útiles de
tipo `com.apple.webClip.managed`. Cada carga incorpora en binario (`<data>`) su
ícono PNG RGB opaco de `180 x 180` píxeles (`Precomposed = true`, sin canal alfa
perimetral para evitar fondos negros al aplicar la máscara de SpringBoard),
activa `FullScreen = true` y fija la URL con el anfitrión desde el cual se
solicitó la descarga (IP LAN o IP Tailscale).

```mermaid
sequenceDiagram
    autonumber
    participant Boot as Primer arranque (herdr-pocket)
    participant Cfg as ~/herdr-pocket/config.json
    participant Safari as Safari en iOS
    participant Profile as Ajustes iOS (ProfileService)
    participant Suite as Servicios (:8765, :8788, :8796)
    participant VSC as code-server (:8795)

    Boot->>Cfg: Genera token CSPRNG (256 bits) y PIN de 6 dígitos
    Safari->>Suite: GET /instalar-apps.mobileconfig (Host: IP_LAN o IP_Tailscale)
    Suite->>Cfg: Lee credenciales e íconos PNG RGB (180x180)
    Suite-->>Safari: XML Plist (7 payloads com.apple.webClip.managed)
    Safari->>Profile: Descarga e instalación del perfil por el usuario
    Profile->>Profile: Registra 7 WebClips fullscreen en SpringBoard
    Profile->>Suite: Apertura de WebClip con ?token=<CSPRNG>
    Suite->>Suite: Valida hmac.compare_digest y emite Set-Cookie (90 días)
    Profile->>VSC: Apertura de WebClip VS Code
    VSC->>Cfg: Lee mismo PIN de 6 dígitos vía $PASSWORD
    VSC-->>Profile: Emite Set-Cookie code-server-session (Argon2, 90 días)
```

### 2. Restricción de `SecureContext` en WebKit y elección de `code-server`

El servidor oficial `code serve-web` (`vscode-reh-web`) cifra su módulo
WebAssembly de validación de protocolo (`vsda_bg.wasm`) y exige que el navegador
lo descifre durante el saludo WebSocket mediante `window.crypto.subtle`
(AES-CBC). Conforme a la especificación W3C Web Cryptography API, WebKit en iOS
expone `crypto.subtle` únicamente en contextos seguros (`https://` o
`localhost`). Al acceder por una dirección IP privada en texto claro
(`http://192.168.x.x` o `http://100.x.y.z`), `crypto.subtle` queda indefinido,
la firma del desafío falla y el servidor rechaza el cliente con
`Unauthorized client refused`.

Para evitar la instalación manual de autoridades certificadoras raíz en el
almacén de confianza de iOS (donde `NSURLSessionWebSocketTask` bloquea
conexiones `wss://` con certificados autofirmados no confiables), el módulo
`vscode-mobile` emplea la distribución autónoma de código abierto `code-server`,
cuya negociación WebSocket se apoya en cookies HTTP firmadas con Argon2 y opera
sin errores sobre HTTP en redes locales o túneles WireGuard.

### 3. Transmisión HEVC y arbitraje de sensores en `dtremotedisplayd`

A partir de iOS 27, el servicio `com.apple.coredevice.displayservice` permite
negociar flujos de video RTP/HEVC y audio del sistema AAC-ELD sobre el túnel
IPv6 de `RemotePairing`. Por política de seguridad del sistema operativo de
Apple (documentada en *Xcode Device Hub*, código de error `9022`), mientras
`dtremotedisplayd` mantiene activa una sesión de observación remota, iOS
inhabilita el acceso de las aplicaciones locales a los sensores de cámara y
micrófono.

Si el usuario cierra únicamente la pestaña del navegador en Ubuntu dejando vivo
el proceso `pymobiledevice3`, el teléfono permanece en estado observado y la
cámara continúa bloqueada. Para resolverlo de forma determinista,
`apps/iphone-mirror/launch-desktop.sh` ejecuta Chromium con un directorio de
perfil dedicado (`--user-data-dir`), reteniendo el proceso en primer plano y
registrando una trampa POSIX (`trap ... EXIT INT TERM`). En el instante en que
la ventana se cierra, el guion envía `SIGINT` al servidor de streaming, lo que
dispara la llamada XPC `com.apple.coredevice.feature.stopmediastream`
(`stopAll = true`), libera la aserción de auditoría en `dtremotedisplayd` y
restablece de inmediato la cámara del iPhone.

```mermaid
sequenceDiagram
    autonumber
    participant Launcher as launch-desktop.sh
    participant Stream as pymobiledevice3 serve-web (:8790)
    participant Chrome as Ventana Chromium (--user-data-dir aislado)
    participant iOS as iOS dtremotedisplayd

    Launcher->>Stream: Inicia túnel RemotePairing en segundo plano
    Stream->>iOS: XPC startmediastream (video HEVC + audio AAC-ELD)
    Note over iOS: iOS activa observación remota<br/>Cámara y micrófono locales bloqueados (código 9022)
    iOS-->>Stream: Flujo UDP RTP/HEVC + AAC-ELD
    Launcher->>Chrome: Abre --app=http://127.0.0.1:8790/ (proceso bloqueante)
    Chrome->>Stream: Suscripción chunked -> decodificador WebCodecs + IndigoHID
    Note over Chrome: El usuario cierra la ventana (X)
    Chrome-->>Launcher: Fin del proceso Chromium -> dispara trap EXIT
    Launcher->>Stream: Señal SIGINT (stop.sh)
    Stream->>iOS: XPC stopmediastream (stopAll: true)
    Note over iOS: stopRemoteObservation<br/>Cámara y micrófono liberados de inmediato
```

### 4. Simulación geoespacial y latido del túnel `RemotePairing`

El controlador `GPSController` en `apps/ios-gps-map/server.py` establece un
túnel `UserspaceRsdTunnel` sobre USB (`usbmuxd`) o Wi-Fi (`CoreDeviceTunnelProxy`
/ `RemotePairing`). En transporte inalámbrico, el par TCP subyacente de iOS
cierra las conexiones inactivas transcurridos aproximadamente 15 a 20 segundos
cuando el vehículo simulado permanece estacionado (`0 km/h`). Para impedir esa
desconexión sin saturar el bus XPC, el servidor combina una cola coalescente de
coordenadas de alta frecuencia con un lazo asíncrono de latido cada `7.0 s` que
verifica la vivacidad de `_transport_watcher`, mide la latencia de ida y vuelta
DVT y reinyecta la posición actual o reconecta transparentemente la sesión.

```mermaid
stateDiagram-v2
    [*] --> Desconectado
    Desconectado --> Descubrimiento: Inicio o reconexión solicitada
    Descubrimiento --> MontajeDDI: USB usbmuxd o Bonjour _remoted._tcp localizado
    Descubrimiento --> Desconectado: Tiempo agotado / dispositivo fuera de red
    MontajeDDI --> TunelActivo: auto_mount() + UserspaceRsdTunnel + LocationSimulation

    state TunelActivo {
        [*] --> EnEspera
        EnEspera --> EnvioCoalescente: Evento de movimiento (joystick / ruta OSRM)
        EnvioCoalescente --> EnEspera: DVT set(lat, lon) confirmado
        EnEspera --> LatidoKeepAlive: Temporizador 7.0 s sin movimiento
        LatidoKeepAlive --> EnEspera: Reenvío de posición + telemetría RTT (ms)
    }

    TunelActivo --> Descubrimiento: Excepción de transporte o watcher finalizado
    TunelActivo --> UbicacionReal: Acción clear_location() (restaura GPS físico)
    UbicacionReal --> EnEspera: Nueva coordenada recibida
```

### 5. Ejecución aislada de R, pasarela de archivos e inspección FHIR R4

Los cuatro módulos alojados en `apps/ubuntu-pocket-suite/server.py` comparten
proceso FastAPI pero aíslan sus efectos laterales:

```mermaid
flowchart LR
    accTitle: Procesamiento interno de los cuatro módulos de ubuntu-pocket-suite
    accDescr: Muestra el flujo de entrada y aislamiento en disco o subprocesos para Ubuntu Drop, R Pocket Lab, Ubuntu Deck y FHIR Pocket.
    REQ["Solicitud autenticada<br/>(:8796)"] --> ROUTER{"Ruta"}

    ROUTER -->|"/api/drop/*"| DROP["Validación Path.resolve()<br/>Escritura por bloques 512 KB<br/>Puente Tkinter clipboard"]
    ROUTER -->|"/api/r/run"| RRUN["Directorio temporal efímero<br/>Rscript --vanilla wrapper.R<br/>Captura plot_%03d.png (200 DPI)"]
    ROUTER -->|"/ws/deck"| DECK["Muestreo psutil asíncrono<br/>wpctl / loginctl / D-Bus<br/>Filtro estricto por UID real"]
    ROUTER -->|"/api/fhir/*"| FHIR["Proxy HTTP sin CORS<br/>Escáner JSON solo lectura<br/>Validador estructural R4"]
```

En **R Pocket Lab**, cada ejecución crea un directorio temporal independiente,
abre un dispositivo gráfico `grDevices::png` a `1560 x 1080` píxeles (200 DPI),
analiza sintácticamente el código con `parse()` y evalúa expresión por expresión
mediante `withVisible(eval(...))` para imprimir de forma automática objetos
`ggplot` o tablas visibles sin requerir llamadas explícitas a `print()`, con un
límite duro de ejecución de 45 segundos. En **FHIR Pocket**, el escáner local de
repositorios recorre directorios con nombres asociados a FHIR exclusivamente en
modo lectura para cargar ejemplos `Bundle`, `Patient` u `Observation` sin tocar
el árbol de trabajo de Git.

### 6. Notificaciones accionables firmadas (HMAC-SHA256) y TLS vía `tailscale serve`

Cuando el lazo supervisor de `herdr-pocket` detecta que una sesión PTY entra en
estado `blocked` o `error`, captura las últimas líneas útiles del búfer sin
secuencias ANSI y publica un objeto JSON UTF-8 hacia el servidor `ntfy`. Para no
transmitir jamás el token maestro ni el PIN a través de un relé de notificaciones
externo, cada botón de acción (`Continua`, `Aprobar (Enter)`, `Ver consola`) se
firma individualmente con una capacidad temporal acotada por acción, dirección de
terminal y marca de expiración (`HMAC-SHA256(token, "ntfy-qa-v1:{action}:{addr}:{exp}")`).

```mermaid
sequenceDiagram
    autonumber
    participant PTY as Sesión Herdr (hc)
    participant Hub as AdminHub (:8788)
    participant Relay as Servidor ntfy (JSON UTF-8)
    participant Lock as Pantalla bloqueada iOS
    participant TLS as Tailscale Serve TLS (:8443-:8446)

    Hub->>PTY: Sondeo hc ls --json (detecta transición a blocked)
    Hub->>PTY: hc read --lines 14 (extrae prompt limpio)
    Hub->>Hub: Firma URLs efímeras HMAC-SHA256 (sin token maestro)
    Hub->>Relay: POST JSON (mensaje + 3 acciones view acotadas)
    Relay-->>Lock: Push APNs con botones de respuesta rápida
    Lock->>TLS: Pulsación prolongada -> GET /api/quick-action/continue?addr=...&exp=...&sig=...
    TLS->>Hub: Reenvío sobre WireGuard / TLS Let's Encrypt del tailnet
    Hub->>Hub: Verifica expiración y hmac.compare_digest
    Hub->>PTY: hc send --force <addr> "continua"
```

De forma complementaria, el guion `scripts/activar-https-tailscale.sh` consulta
los dominios `CertDomains` del nodo en `tailscale status --json` y configura
proxies TLS locales en segundo plano (`tailscale serve --bg --https=8443..8446`)
hacia `127.0.0.1:8788`, `:8795`, `:8796` y `:8765`. Cuando `herdr-pocket`
detecta dicha configuración activa, emite automáticamente las siete entradas del
perfil `.mobileconfig` bajo `https://<nodo>.<tailnet>.ts.net`, habilitando
`SecureContext` completo en WebKit sin instalar certificados raíz manuales.

## Instalación

La instalación despliega copias operativas independientes en el directorio
personal del usuario (`~/herdr-pocket`, `~/ubuntu-pocket-suite`,
`~/ios-gps-map`, `~/iphone-mirror`, `~/vscode-mobile`), preservando intacto este
repositorio y cualquier otro proyecto en `~/Documentos/GitHub`.

```bash
git clone https://github.com/f-slg/ubuntu-iphone-suite.git
cd ubuntu-iphone-suite
./install.sh
```

El guion realiza de forma desatendida las siguientes operaciones sin solicitar
`sudo`: instala `uv` y `pymobiledevice3` en `~/.local/bin` si no existen, crea
los entornos virtuales aislados de Python, descarga la edición Linux `x86_64` de
`code-server`, registra y arranca las cuatro unidades en
`~/.config/systemd/user/` y deposita los lanzadores `.desktop` validados en el
menú de aplicaciones y en el Escritorio.

<details>
<summary><strong>Dependencias opcionales del sistema en Ubuntu 24.04 / 26.04</strong></summary>

Para habilitar todas las capacidades opcionales en una instalación mínima de
Ubuntu:

```bash
# Motor R y bibliotecas espaciales para R Pocket Lab
sudo apt update
sudo apt install -y r-base python3-tk libnotify-bin wireplumber

# Google Chrome o Chromium con soporte WebCodecs HEVC para el visor de iPhone Mirroring
google-chrome --version
```

</details>

<details>
<summary><strong>Administración manual de las unidades systemd --user</strong></summary>

```bash
# Consultar estado operativo de los cuatro servidores
systemctl --user status herdr-pocket ubuntu-pocket-suite ios-gps-map vscode-mobile

# Reiniciar un servicio específico tras editar su configuración
systemctl --user restart ubuntu-pocket-suite.service

# Inspeccionar registros de ejecución en tiempo real
journalctl --user -u herdr-pocket -u ubuntu-pocket-suite -u ios-gps-map -f
```

</details>

## Emparejamiento de CoreDevice sin privilegios

Los módulos web (**Herdr Pocket**, **VS Code**, **Ubuntu Drop**, **R Pocket**,
**Ubuntu Deck** y **FHIR Pocket**) funcionan de inmediato sobre la red Wi-Fi sin
ningún requisito especial en iOS. Únicamente los dos módulos que actúan sobre
servicios internos del teléfono (**iOS GPS Map 3D** e **iPhone Mirroring**)
requieren activar el **Modo Desarrollador** en el iPhone (*Ajustes → Privacidad
y seguridad → Modo Desarrollador*) y realizar un emparejamiento inicial por USB:

```bash
# 1. Conectar el iPhone desbloqueado por USB y montar la imagen de desarrollador (DDI)
~/.local/bin/pymobiledevice3 mounter auto-mount

# 2. Habilitar conexiones inalámbricas de lockdown y generar el registro RemotePairing
~/.local/bin/pymobiledevice3 lockdown wifi-connections --state on
~/.local/bin/pymobiledevice3 remote pair
```

Acepta el código de confianza en la pantalla del teléfono. El registro queda
almacenado en `~/.pymobiledevice3/remote_<UDID>.plist`, permitiendo desconectar
el cable USB y operar tanto el simulador GPS como el espejo de pantalla por
Wi-Fi.

## Aprovisionamiento en iOS y operación remota por Tailscale

1. **En red local (Wi-Fi):** abre `http://127.0.0.1:8788` en Ubuntu, selecciona
   la pestaña **Enlace & Push** y escanea el código QR con la cámara del iPhone.
   Dentro de Safari en el teléfono, pulsa **Instalar Pack de 7 Apps** e instala
   el perfil descargado desde *Ajustes → Perfil descargado*.
2. **En movilidad (4G / 5G / redes externas):** ejecuta el lanzador **Activar
   Tailscale 4G-5G** del Escritorio (o `./scripts/activar-tailscale-remoto.sh`).
   Una vez asignada la dirección privada `100.x.y.z` y conectada la aplicación
   Tailscale en iOS bajo la misma cuenta, accede a `http://100.x.y.z:8788`,
   descarga nuevamente el perfil `.mobileconfig` y reemplaza el anterior. Los
   siete WebClips quedarán vinculados de forma permanente a la dirección IP
   privada del túnel WireGuard, operando indistintamente dentro y fuera de la
   red doméstica.

## Modelo de seguridad, alcance y límites

| Aspecto | Implementación y límites conocidos |
|---|---|
| **Gestión de credenciales** | `~/herdr-pocket/config.json` genera en el primer arranque un token URL-safe de 256 bits y un PIN numérico de 6 dígitos mediante `secrets`. Ningún secreto ni identificador de hardware (`UDID`) se almacena en el código fuente. |
| **Verificación y sesiones** | Los servicios FastAPI validan credenciales con comparación en tiempo constante (`hmac.compare_digest`). `code-server` deriva su cookie de sesión con Argon2. |
| **Confinamiento de archivos** | Todas las operaciones de lectura y descarga normalizan rutas mediante `Path.resolve()` y comprueban pertenencia estricta al prefijo raíz autorizado para impedir saltos de directorio (*path traversal*). |
| **Control de procesos** | La acción `kill_pid` en *Ubuntu Deck* restringe el envío de `SIGTERM` a procesos cuyo UID real coincida con el usuario actual y excluye explícitamente procesos base de la sesión gráfica (`gnome-shell`, `systemd`, `pipewire`, `Xwayland`). |
| **Requisitos de versión iOS** | La simulación de ubicación DVT es compatible con iOS 17 en adelante mediante túneles en espacio de usuario. La transmisión de pantalla `com.apple.coredevice.displayservice` (`serve-web`) exige **iOS 27.0 o superior**, versión a partir de la cual `dtremotedisplayd` emite fotogramas RTP/HEVC. |
| **Aislamiento de estado en R** | *R Pocket Lab* ejecuta cada petición en un proceso `Rscript --vanilla` limpio para garantizar reproducibilidad y evitar fugas de memoria en segundo plano; las variables no persisten en RAM entre ejecuciones sucesivas salvo que el usuario las guarde explícitamente en disco. |
| **Transporte sin TLS en LAN** | El tráfico HTTP viaja en claro dentro del segmento Wi-Fi local y cifrado extremo a extremo con ChaCha20-Poly1305 cuando circula sobre la interfaz `tailscale0`. No se recomienda exponer los puertos `8765`, `8788`, `8795` ni `8796` mediante reenvío de puertos WAN públicos sin un proxy inverso TLS. |

## Estructura del árbol de fuentes

```text
ubuntu-iphone-suite/
├── README.md                        # Especificación técnica, diagramas y guía de despliegue
├── LICENSE                          # Licencia MIT
├── install.sh                       # Despliegue automatizado en espacio de usuario
├── assets/icons/                    # Activos gráficos PNG RGB opacos (180x180 y 512x512)
├── apps/
│   ├── herdr-pocket/                # Pasarela Herdr, visor RevealJS, encuestas QR y perfil .mobileconfig
│   ├── ubuntu-pocket-suite/         # Servidor unificado: Ubuntu Drop, R Pocket Lab, Deck y FHIR R4
│   ├── ios-gps-map/                 # Simulador geoespacial 3D sobre UserspaceRsdTunnel
│   ├── iphone-mirror/               # Visor HEVC/AAC-ELD con liberación automática de sensores
│   └── vscode-mobile/               # Configuración móvil y arranque de code-server
├── scripts/
│   ├── activar-tailscale-remoto.sh  # Activación de red mallada e impresión de QR 100.x.y.z
│   ├── activar-https-tailscale.sh   # Configuración de proxies TLS Let's Encrypt con tailscale serve
│   └── pausar-tailscale-remoto.sh   # Desconexión temporal de interfaz Tailscale
├── systemd/                         # Plantillas portables systemd --user (especificador %h)
├── tests/                           # Batería pytest (firmas HMAC, WebClips, FHIR R4, confinamiento y auditoría)
└── .github/workflows/ci.yml         # Integración continua con ShellCheck, Node y pytest
```

## Verificación continua y pruebas

El flujo `.github/workflows/ci.yml` valida en cada cambio la sintaxis de los
guiones POSIX/Bash mediante `shellcheck -S error`, comprueba los bloques
JavaScript incrustados con `node --check`, verifica que todos los íconos iOS sean
matrices PNG RGB opacas sin canal alfa, audita la ausencia de rutas personales o
secretos y ejecuta la batería funcional de `pytest`:

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --no-project \
  --with pytest --with httpx --with fastapi --with uvicorn \
  --with segno --with requests --with psutil --with pillow \
  --with python-multipart \
  pytest -v -p no:cacheprovider
```

## Autoría y licencia

Desarrollado por **Dr. Fabricio Salas Guerrero** ([@f-slg](https://github.com/f-slg)).
Distribuido bajo los términos de la licencia **MIT**; véase [LICENSE](LICENSE).
