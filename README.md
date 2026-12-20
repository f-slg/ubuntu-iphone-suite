# 🚀 Ubuntu ↔ iPhone Pocket Suite

> **Ecosistema completo de integración bidireccional entre Linux (Ubuntu Workstation) y iPhone (iOS 17–27+)** — sin `root` para los túneles CoreDevice, con **7 aplicaciones móviles instalables a pantalla completa** en iOS (`.mobileconfig` WebClips + PWA Retina), **Espejo interactivo de pantalla/audio/portapapeles**, **Simulador GPS 3D por calles** y **acceso remoto global 4G/5G con Tailscale**.

![Ubuntu](https://img.shields.io/badge/Ubuntu-24.04%20%7C%2026.04%20LTS-E95420?logo=ubuntu&logoColor=white)
![iOS](https://img.shields.io/badge/iOS-17%20--%2027%2B-000000?logo=apple&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.11%2B%20%7C%20FastAPI-3776AB?logo=python&logoColor=white)
![R](https://img.shields.io/badge/R-4.x%20%7C%20ggplot2%20%7C%20Quarto-276DC3?logo=r&logoColor=white)
![FHIR](https://img.shields.io/badge/HL7-FHIR%20R4-E11D48)
![License](https://img.shields.io/badge/Licencia-MIT-22C55E)

---

## 📱 Galería de Aplicaciones de la Suite

Todas las aplicaciones móviles se instalan **de golpe en 1 solo toque** en la pantalla de inicio del iPhone mediante un perfil de configuración estándar de Apple (`/instalar-apps.mobileconfig`), abriendo **100 % a pantalla completa sin barras de Safari** y con íconos Retina RGB nativos:

| Ícono | Aplicación | Puerto / Ruta | Propósito principal |
| :---: | :--- | :--- | :--- |
| <img src="assets/icons/herdr-pocket-180.png" width="62" alt="Herdr Pocket" /> | **Herdr Pocket & Modo Cátedra** | `:8788/` | Control móvil de terminales y agentes IA (**Herdr**), `git diff`, agentes de respaldo, control remoto de presentaciones **Quarto RevealJS**, puntero láser y encuestas QR en vivo para estudiantes. |
| <img src="assets/icons/vscode-180.png" width="62" alt="VS Code Mobile" /> | **VS Code Mobile** | `:8795/` | Tu **Visual Studio Code** local completo en Safari/PWA sobre HTTP LAN y Tailscale (sin bloqueo `WebCrypto`), compartiendo tus extensiones de escritorio y detección automática multi-repositorio Git. |
| <img src="assets/icons/drop-180.png" width="62" alt="Ubuntu Drop" /> | **Ubuntu Drop** | `:8796/drop` | *"AirDrop"* privado iPhone ↔ Ubuntu: envío múltiple de fotos, cámara en directo, PDFs y audios; descarga/compartición nativa hacia WhatsApp/Archivos; y **portapapeles bidireccional en vivo** (`Ctrl+V`). |
| <img src="assets/icons/r-180.png" width="62" alt="R Pocket Lab" /> | **R Pocket Lab** | `:8796/r` | Consola interactiva de **R** conectada a tu estación Ubuntu con renderizado de gráficos **Retina HD (200 DPI)** (`ggplot2`, `geoecu`, `pobecu`, `fhirviews`) listos para guardar o compartir desde el celular. |
| <img src="assets/icons/deck-180.png" width="62" alt="Ubuntu Deck" /> | **Ubuntu Stream Deck & Monitor** | `:8796/deck` | Telemetría en tiempo real por WebSocket (CPU, RAM, Disco, Red KB/s, Audio %, Temperatura y Top Procesos) + botonera táctil tipo *Stream Deck* (volumen, bloqueo de PC, despertar/apagar pantalla y avisos). |
| <img src="assets/icons/gps3d-180.png" width="62" alt="GPS 3D Pocket" /> | **iOS GPS Map 3D** | `:8765/` | Simulador GPS 3D estilo videojuego con **MapLibre GL**, ruteo real por calles (**OSRM**), buscador **Photon**, planificador Origen (A) → Destino (B), joystick táctil, patrullaje e itinerarios por Wi-Fi o USB. |
| <img src="assets/icons/fhir-180.png" width="62" alt="FHIR Pocket" /> | **FHIR Pocket R4** | `:8796/fhir` | Inspector táctil **HL7 FHIR R4**: consultas sin problemas CORS a servidores HAPI/SMART/localhost, explorador de solo lectura de recursos JSON locales y validador estructural clínico. |
| <img src="assets/icons/tailscale-512.png" width="62" alt="iPhone Mirroring & Tailscale" /> | **iPhone Mirroring & Acceso 4G/5G** | `:8790/` + Mesh VPN | Espejo interactivo de pantalla LCD (HEVC 60 fps), audio estéreo AAC-ELD, control táctil/teclado y portapapeles universal en Ubuntu + lanzador de escritorio para roaming global 4G/5G vía **Tailscale**. |

---

## 🏗️ Arquitectura del Sistema

```mermaid
flowchart LR
    subgraph iPhone["📱 iPhone (Wi-Fi Local o 4G/5G Tailscale)"]
        PWA1["🤖 Herdr Pocket & Cátedra"]
        PWA2["💻 VS Code Mobile"]
        PWA3["⚡ Ubuntu Drop"]
        PWA4["📊 R Pocket Lab"]
        PWA5["🖥️ Ubuntu Deck"]
        PWA6["🕹️ GPS 3D Pocket"]
        PWA7["🏥 FHIR Pocket R4"]
        IOSD["📡 CoreDevice / DVT / DisplayService"]
    end

    subgraph Ubuntu["🐧 Ubuntu Workstation (systemd --user sin sudo)"]
        HP["herdr-pocket.service (:8788)"]
        VS["vscode-mobile.service (:8795)"]
        UPS["ubuntu-pocket-suite.service (:8796)"]
        GPS["ios-gps-map.service (:8765)"]
        MIR["iphone-mirror (:8790)"]

        HC["Terminales Herdr (Claude / Codex / Agy)"]
        RENG["Motor R + ggplot2 / Quarto"]
        FS["~/UbuntuDrop & Repositorios Git"]
    end

    PWA1 <-->|"HTTP + WS (PIN / Token)"| HP
    PWA2 <-->|"code-server 4.x"| VS
    PWA3 & PWA4 & PWA5 & PWA7 <-->|"HTTP + WS"| UPS
    PWA6 <-->|"HTTP + WS"| GPS

    HP <--> HC
    UPS <--> RENG
    UPS <--> FS
    VS <--> FS

    GPS <-->|"Túnel Userspace RemotePairing Wi-Fi / USB"| IOSD
    MIR <-->|"HEVC RTP + Audio + IndigoHID + Pasteboard"| IOSD
```

---

## ✨ Detalle de los 8 Módulos

### 1. 🤖 Herdr Pocket & Modo Cátedra (`apps/herdr-pocket`, puerto `8788`)
- **Orquestación móvil de agentes IA:** visualiza todas tus terminales activas en **Herdr**, filtra terminales bloqueadas esperando confirmación, inspecciona la salida limpia en tiempo real, envía `▶ Continua` (con `--force` automático en diálogos interactivos), envía teclas rápidas (`Enter`, `↑`, `↓`, `1`, `Esc`), revisa `git status` / `git diff` coloreado y lanza agentes de respaldo en el mismo directorio.
- **Modo Cátedra (Control Docente):** escanea automáticamente presentaciones `.html` y `.qmd` de **Quarto RevealJS**, abre el visor `/projector` en el monitor/proyector de Ubuntu, sincroniza notas del orador tipo teleprompter con cronómetro en tu iPhone, ofrece **puntero láser virtual** al deslizar el dedo y lanza **encuestas en vivo con código QR (`/vote`)** para que los estudiantes voten desde sus celulares.
- **Alertas Push (`ntfy`) e Instalador `.mobileconfig`:** envía notificaciones push cuando un agente se detiene y genera dinámicamente el paquete `ubuntu-apps.mobileconfig` con las 7 apps preautenticadas.

### 2. ⚡ Ubuntu Drop (`apps/ubuntu-pocket-suite/drop.html`, puerto `8796/drop`)
- Subida multiparte directa desde la fototeca, archivos o cámara del iPhone hacia `~/UbuntuDrop/Recibidos` con notificación nativa `notify-send` en el escritorio GNOME.
- Explorador remoto de *Bandeja Drop*, *Descargas*, *Documentos* e *Imágenes* de Ubuntu con descarga directa e integración con la hoja nativa `navigator.share` de iOS.
- **Puente de portapapeles bidireccional:** envía fragmentos de texto o enlaces del iPhone directo al portapapeles `Ctrl+V` de Ubuntu y recupera lo copiado en el escritorio con historial persistente.

### 3. 📊 R Pocket Lab (`apps/ubuntu-pocket-suite/r.html`, puerto `8796/r`)
- Ejecuta scripts en `/usr/bin/Rscript` en entornos limpios con captura automática multipágina en **alta resolución Retina (`1560×1080 @ 200 DPI`)**.
- Incluye plantillas instantáneas para análisis demográfico, epidemiológico y cartográfico (`ggplot2`, `dplyr`, `geoecu`, `pobecu`, `fhirviews`) con descarga PNG y compartición directa desde el iPhone.

### 4. 🖥️ Ubuntu Stream Deck & Monitor (`apps/ubuntu-pocket-suite/deck.html`, puerto `8796/deck`)
- Panel en vivo vía WebSocket cada `1.6 s`: uso global y por hilos de CPU, memoria RAM, disco, tráfico de red (`↓/↑ KB/s`), temperatura, batería y volumen actual de PipeWire (`wpctl`).
- Botonera táctil *Stream Deck*: subir/bajar/silenciar audio, bloquear sesión (`loginctl lock-session`), apagar o despertar monitor (`org.gnome.ScreenSaver`), abrir carpeta Drop, mostrar notificaciones emergentes en pantalla y finalizar procesos de usuario colgados.

### 5. 🏥 FHIR Pocket Inspector (`apps/ubuntu-pocket-suite/fhir.html`, puerto `8796/fhir`)
- Cliente REST **HL7 FHIR R4** con proxy del lado del servidor (evita bloqueos CORS en Safari móvil) preconfigurado para **HAPI FHIR R4**, **SMART Health IT** o servidores locales.
- Resumen clínico automático de `Bundle`, `Patient`, `Observation`, `Condition` y `Encounter` resaltando codificaciones clínicas (LOINC, SNOMED CT, CIE-10).
- Escáner **estrictamente de solo lectura** de recursos JSON FHIR locales y validador estructural R4.

### 6. 🕹️ iOS GPS Map 3D (`apps/ios-gps-map`, puerto `8765`)
- Simulador interactivo 3D con edificios extruidos, terreno 3D, cámara de persecución tipo videojuego, joystick analógico táctil, teclas `WASD`/flechas y soporte para mando Gamepad Bluetooth/USB.
- Ruteo real sobre calles con **OSRM** (auto, bicicleta, peatón), buscador predictivo e intersecciones con **Photon**, planificador **Origen (A) → Destino (B)**, indicaciones giro a giro tipo Waze, grabación de macros e itinerarios programados.
- **Keep-alive Wi-Fi cada 7 s:** mantiene vivo el túnel `RemotePairing` inalámbrico de iOS sin desconexiones por inactividad. En `127.0.0.1` abre sin contraseña en Ubuntu; desde la red solicita el PIN móvil.

### 7. 📱 iPhone Mirroring en Ubuntu (`apps/iphone-mirror`, puerto `8790`)
- Basado en `pymobiledevice3 developer core-device display serve-web` (iOS 27+): transmite video **HEVC en vivo**, **audio del sistema 48 kHz estéreo**, toques con el mouse, teclado físico, botones de hardware en el bisel y **Portapapeles Universal** (texto e imágenes).
- **Liberación automática de cámara iOS:** Apple bloquea por seguridad la cámara del iPhone mientras `dtremotedisplayd` transmite pantalla. El lanzador `launch-desktop.sh` vincula el ciclo de vida del stream a la ventana de Chrome (`trap ... EXIT`), deteniendo `DisplayService` y liberando la cámara del iPhone en el instante en que cierras la ventana con la `X`.

### 8. 💻 VS Code Mobile + 🌐 Tailscale 4G/5G (`apps/vscode-mobile` & `scripts/`)
- Ejecuta `code-server` standalone sobre HTTP/Tailscale (evitando el fallo `Unauthorized client refused` que ocurre en Safari iOS cuando `crypto.subtle` no está disponible en IPs locales `http://`), preconfigurado para pantallas móviles (sin minimapa, `wordWrap: "on"`, detección de subcarpetas Git y extensiones compartidas con tu VS Code de escritorio).
- Incluye lanzador directo en el Escritorio de Ubuntu (`Activar Tailscale 4G-5G`) para habilitar roaming global cifrado punto a punto desde cualquier red celular.

---

## ⚡ Instalación Rápida (1 Comando)

### Requisitos previos en Ubuntu
- **Ubuntu 24.04 / 26.04 LTS** con Python 3.11+, `curl` y `git` (opcionales recomendados: `/usr/bin/Rscript` para *R Pocket Lab*, `google-chrome` para *iPhone Mirroring* WebCodecs HEVC).
- **iPhone con Modo Desarrollador activado** (*Ajustes → Privacidad y seguridad → Modo Desarrollador*) para las funciones de túnel físico/inalámbrico (*GPS 3D* e *iPhone Mirroring*).

### Paso 1: Clonar e instalar la suite
```bash
git clone https://github.com/f-slg/ubuntu-iphone-suite.git
cd ubuntu-iphone-suite
chmod +x install.sh
./install.sh
```
El instalador despliega los módulos independientes en tu directorio `$HOME` (sin ensuciar otros repositorios), crea los entornos virtuales con `uv`, descarga `code-server` standalone, registra y arranca los **4 servicios `systemd --user`** (sin requerir `sudo`) y crea los accesos directos en tu menú de aplicaciones y Escritorio.

### Paso 2: Emparejar tu iPhone por Wi-Fi sin root (solo 1 vez para GPS 3D / Espejo)
Conecta tu iPhone por cable USB desbloqueado la primera vez y ejecuta:
```bash
# 1. Montar DeveloperDiskImage / Personalized DDI
~/.local/bin/pymobiledevice3 mounter auto-mount

# 2. Habilitar conexiones inalámbricas y crear par RemotePairing (acepta el código en pantalla del iPhone)
~/.local/bin/pymobiledevice3 lockdown wifi-connections --state on
~/.local/bin/pymobiledevice3 remote pair
```
A partir de ese momento puedes desconectar el cable USB: tanto **GPS 3D** como **iPhone Mirroring** se conectarán de forma **100 % inalámbrica por Wi-Fi**.

### Paso 3: Instalar el Pack de 7 Apps en la pantalla de inicio del iPhone
1. Abre `http://127.0.0.1:8788` en tu Ubuntu (o mira el PIN autogenerado en `~/herdr-pocket/config.json`) y ve a la pestaña **`📲 Enlace & Push`**.
2. Escanea el código QR con la cámara de tu iPhone para abrir **Herdr Pocket** en Safari.
3. Toca el botón verde **`🍏 Instalar Pack de 7 Apps en mi iPhone`** → **Permitir** → abre **Ajustes → Perfil descargado → Instalar**.

### Paso 4 (Opcional): Conexión desde cualquier lugar o señal 4G/5G con Tailscale
Haz doble clic en el ícono **`Activar Tailscale 4G-5G`** creado en tu Escritorio de Ubuntu (o ejecuta `./scripts/activar-tailscale-remoto.sh`):
1. Instala y vincula **Tailscale** escaneando el QR en terminal.
2. Instala la app gratuita **Tailscale** del App Store en tu iPhone con la misma cuenta y activa la VPN.
3. Escanea el nuevo QR `http://100.x.y.z:8788` e instala el Pack de 7 Apps sobre tu IP `100.x.y.z` para usar toda tu estación Ubuntu desde cualquier red móvil del mundo.

---

## 🛠️ Gestión de Servicios (`systemd --user`)

Todos los servidores corren en espacio de usuario sin privilegios de `root` y arrancan automáticamente al iniciar sesión:

```bash
# Ver estado de los 4 servidores
systemctl --user status herdr-pocket ubuntu-pocket-suite ios-gps-map vscode-mobile

# Reiniciar toda la suite
systemctl --user restart herdr-pocket ubuntu-pocket-suite ios-gps-map vscode-mobile

# Ver logs en tiempo real
journalctl --user -u herdr-pocket -u ubuntu-pocket-suite -f
```

---

## 🔒 Diseño de Seguridad y Privacidad

- **Cero secretos en el repositorio:** `config.json`, `data.json`, tokens, cookies y sesiones locales están excluidos en `.gitignore`. En el primer arranque se genera criptográficamente (`secrets`) un **PIN único de 6 dígitos** y un **token de 256 bits** compartido por toda la suite.
- **Comparación en tiempo constante:** validación de tokens y PINs mediante `hmac.compare_digest`.
- **Confinamiento estricto de rutas:** todas las lecturas/descargas de archivos validan `Path.resolve()` contra directorios raíz permitidos para impedir *path traversal*.
- **Protección de procesos críticos:** el administrador de procesos de *Ubuntu Deck* solo permite enviar `SIGTERM` a procesos pertenecientes al mismo UID del usuario, bloqueando procesos de sesión críticos (`gnome-shell`, `systemd`, `pipewire`, `Xwayland`).
- **Aislamiento en red pública:** al usar **Tailscale** (WireGuard punto a punto), ningún puerto necesita abrirse en tu router doméstico ni exponerse a Internet público.

---

## 📂 Estructura del Repositorio

```text
ubuntu-iphone-suite/
├── README.md                        # Documentación general y arquitectura
├── LICENSE                          # Licencia MIT
├── install.sh                       # Instalador automático portable (1 comando)
├── assets/icons/                    # Íconos Retina HD (180x180 y 512x512 RGB opacos)
├── apps/
│   ├── herdr-pocket/                # Control de agentes Herdr, Modo Cátedra y generador .mobileconfig
│   ├── ubuntu-pocket-suite/         # Ubuntu Drop, R Pocket Lab, Ubuntu Deck y FHIR Pocket R4
│   ├── ios-gps-map/                 # Simulador GPS 3D MapLibre + OSRM + Photon (USB/Wi-Fi/Móvil)
│   ├── iphone-mirror/               # Espejo interactivo HEVC + Audio + Portapapeles + Auto-Unlock cámara
│   └── vscode-mobile/               # Servidor VS Code móvil optimizado para Safari iOS y Tailscale
├── scripts/
│   ├── activar-tailscale-remoto.sh  # Activador interactivo 4G/5G con generador de QR en terminal
│   └── pausar-tailscale-remoto.sh   # Pausa rápida de acceso externo (tailscale down)
└── systemd/                         # Unidades portables systemd --user (usando especificador %h)
```

---

## 👤 Autor y Licencia

Desarrollado por **Dr. Fabricio Salas Guerrero** ([@f-slg](https://github.com/f-slg)).  
Distribuido bajo la licencia **MIT** — consulta el archivo [LICENSE](LICENSE) para más detalles.
