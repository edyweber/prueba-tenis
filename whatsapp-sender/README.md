# Envíos de WhatsApp desde un CSV

Plataforma web simple para mandar mensajes de WhatsApp a una lista de números (archivo CSV) usando la
**WhatsApp Cloud API** oficial de Meta.

**Cómo se usa:** subís el CSV, elegís una plantilla aprobada, indicás qué columna va en cada variable,
revisás la vista previa, te mandás una prueba y enviás. Después ves en tiempo real cuáles fueron
enviados, entregados, leídos o fallidos, y podés descargar el resultado en CSV.

Además:

- Corrige solo los números: saca espacios y guiones, agrega el código de país y, para Argentina, el 9 y saca el 0 y el 15.
- Descarta números inválidos, duplicados y personas que pidieron la baja.
- Si alguien responde *BAJA*, *STOP*, *CANCELAR* o similar, lo agrega solo a la lista de bajas.
- Limita la velocidad de envío y reintenta si Meta pide esperar.
- Pausa la campaña sola si hay un error general (token vencido, plantilla inexistente, problema de pago).
- Tiene **modo demo** para probar todo sin enviar nada.

---

## 1. Instalación

Requiere Python 3.10 o más nuevo.

```bash
cd whatsapp-sender
python -m venv .venv
source .venv/bin/activate        # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # en Windows: copy .env.example .env
```

Arrancar:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Abrí http://localhost:8000. Mientras no completes el token en `.env`, funciona en **modo demo**.

## 2. Datos de Meta que tenés que poner en `.env`

En [developers.facebook.com](https://developers.facebook.com/apps):

1. **Crear app** → tipo *Business (Empresa)* → asociarla a tu cuenta de Business Manager.
2. En la app, agregar el producto **WhatsApp**.
3. En **WhatsApp → Configuración de la API** vas a ver:
   - **Identificador del número de teléfono** → `WHATSAPP_PHONE_NUMBER_ID`
   - **Identificador de la cuenta de WhatsApp Business** → `WHATSAPP_WABA_ID`
   - Ahí mismo podés **agregar tu número real** de la empresa. Ese número no puede estar activo
     en la app común de WhatsApp ni en WhatsApp Business.
4. **Token permanente.** El que muestra la página vence a las 24 horas. Para tener uno que no venza:
   Business Manager → *Configuración del negocio* → *Usuarios del sistema* → *Agregar* (rol Admin) →
   *Asignar activos* (tu app y tu cuenta de WhatsApp, con control total) → *Generar token*, con los permisos
   `whatsapp_business_messaging` y `whatsapp_business_management`. Ese token va en `WHATSAPP_TOKEN`.
5. **Método de pago:** en el Administrador de WhatsApp, agregá una tarjeta. Sin eso solo se puede usar el número de prueba.

### Plantillas

Si la persona no te escribió en las últimas 24 horas, WhatsApp **solo** permite enviarle plantillas
aprobadas. Se crean en el **Administrador de WhatsApp → Plantillas de mensajes**. Ejemplo:

> Hola {{1}}, te recordamos tu turno del {{2}} a las {{3}}. ¡Te esperamos!

Categorías: **Utilidad** (avisos y recordatorios, más barata), **Marketing** (promociones) y **Autenticación** (códigos).
La aprobación suele tardar entre minutos y unas horas. Cuando esté aprobada, aparece sola en la plataforma.

La plataforma soporta variables en el encabezado y en el cuerpo, imagen, video o documento en el
encabezado (con un link público) y botones con URL variable.

## 3. Webhook (para ver entregados, leídos y fallidos, y registrar bajas)

Sin webhook los mensajes se envían igual, pero solo vas a ver el estado "Enviado".

Meta tiene que poder llegar a tu servidor por **HTTPS**, así que la plataforma tiene que estar publicada.
Para probarla desde tu compu podés usar [ngrok](https://ngrok.com) o `cloudflared tunnel`.

1. En la app de Meta: **WhatsApp → Configuración → Webhook → Editar**.
   - URL de devolución de llamada: `https://TU-DOMINIO/webhook`
   - Token de verificación: el mismo texto que pusiste en `WEBHOOK_VERIFY_TOKEN`
2. En **Campos del webhook**, suscribite a **`messages`**.
3. Recomendado: copiá la *Clave secreta de la app* (Configuración de la app → Básica) en `META_APP_SECRET`
   para que la plataforma rechace llamadas falsas.

## 4. Si la publicás en internet

Completá `APP_PASSWORD` (y `APP_USER`) en el `.env`. El navegador va a pedir usuario y contraseña
para entrar. El webhook de Meta sigue funcionando sin contraseña.

## 5. Reglas de Meta que conviene conocer

- **Consentimiento:** solo mandá mensajes a personas que aceptaron recibirlos. Si muchos te bloquean
  o te reportan, baja la *calidad* del número (se ve en la pantalla principal) y Meta puede limitarlo.
- **Límite diario:** un número nuevo puede iniciar conversaciones con **250 personas distintas cada 24 horas**.
  Ese límite sube (1.000 → 10.000 → 100.000 → ilimitado) si verificás la empresa en Business Manager,
  enviás con regularidad y mantenés buena calidad. La plataforma te avisa si la lista supera tu límite.
- **Costo:** Meta cobra por mensaje de plantilla entregado, según el país y la categoría. Ver la
  [tabla de precios de Meta](https://developers.facebook.com/docs/whatsapp/pricing).
- **Marketing:** Meta puede no entregar mensajes de marketing a usuarios que ya recibieron muchos
  (error 131049). No es un problema de la plataforma.

## Formato del CSV

- Separador coma `,` o punto y coma `;` (se detecta solo). Acepta UTF-8 o el formato de Excel.
- Una fila de encabezado. La columna del teléfono se detecta sola si se llama *telefono*, *celular*, *whatsapp*, etc.
- Los números pueden venir como `+54 9 11 2345-6789`, `011 15 2345-6789`, `5491123456789`… Los que no
  tienen código de país se completan con `DEFAULT_COUNTRY_CODE` (54 por defecto).
- Si exportás desde Excel, poné la columna de teléfonos como **Texto**. Si no, Excel la convierte a `5,49E+12` y el número se pierde.

Hay un ejemplo en [`ejemplo.csv`](ejemplo.csv).

## Desarrollo

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Estructura:

| Archivo | Qué hace |
|---|---|
| `app/main.py` | Pantallas web, descarga de resultados y webhook |
| `app/whatsapp.py` | Llamadas a la API de Meta y explicación de errores |
| `app/sender.py` | Validación de contactos y envío en segundo plano |
| `app/message_templates.py` | Variables de las plantillas y vista previa |
| `app/phones.py` | Normalización de teléfonos |
| `app/csv_import.py` | Lectura del CSV |
| `app/db.py` | Base de datos SQLite (`data/whatsapp_sender.db`) |

Limitaciones: el envío corre dentro del mismo proceso, así que hay que usar **un solo worker** de uvicorn
(es lo que pasa por defecto). Si el servidor se reinicia en medio de un envío, la campaña queda
*Pausada* y se reanuda con un clic, sin repetir los mensajes que ya salieron.
