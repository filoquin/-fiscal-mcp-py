---
name: facturar-arca
description: Emite y consulta facturas electrónicas de ARCA (ex AFIP) con el MCP fiscal-mcp (WSFE). Activar cuando pidan "facturame", "haceme una factura", "emití una nota de crédito", "qué facturas hice", "traeme la última factura", "buscá la factura N", o cualquier pedido de emitir o consultar comprobantes electrónicos de ARCA.
---

# Facturar con ARCA (fiscal-mcp)

El MCP `fiscal-mcp` tiene una tool por método de ARCA. Controla solo la forma de los datos. **Qué comprobante corresponde y cómo se arman los importes lo decide esta guía**, y ARCA rechaza lo que no cumple.

Reglas de toda la guía:

- **Nunca autorices sin una confirmación explícita** de la persona sobre el resumen final. En producción un comprobante autorizado no se borra: se corrige con una nota de crédito.
- **El certificado y la clave nunca pasan por el chat.** Si la persona los pega, no los uses y pedile que los cargue como dice el paso 1.
- **Homologación por defecto.** Usá producción solo si la persona lo pide con esas palabras.
- Pedí solo lo que falta. Lo que ya sabés de la conversación, no lo vuelvas a preguntar.

## 1. Conexión

1. Preguntá **con qué CUIT** factura la persona, si no lo dijo. No lo propongas ni lo adivines: el server responde solo por el CUIT que le preguntan.
2. `list_sessions(cuit, environment)`. Si hay una sesión con `wsfe` vigente, usá su `session_id`. Para buscar clientes en el padrón también hace falta `ws_sr_padron_a5`.
3. Si no hay, `login(cuit, services=["wsfe", "ws_sr_padron_a5"], environment)`, sin `secret_ref`: si el cliente tiene un solo certificado, el server lo usa.
   - Si un servicio falla, el resto de la sesión sirve igual. Mostrá el error del que falló.
   - Si el server dice que falta `secret_ref`, preguntale a la persona dónde está su certificado (por ejemplo `local:<nombre>`) y repetí el login con ese dato.
   - Si dice que el cliente no puede operar ese CUIT, decíselo tal cual: no busques otro.
4. Si el certificado no existe o no está cargado, preguntá **dónde están el certificado y la clave** del CUIT. Quien opera el server los da de alta:
   - Copia `<nombre>.crt` y `<nombre>.key` en `~/.local/share/fiscal-mcp/secrets/` (o en `$FISCAL_MCP_DATA_DIR/secrets/`). La clave queda con `chmod 600`.
   - Le da permiso al cliente: `fiscal-mcp client add <cliente> --cuit <CUIT> --secret local:<nombre>`. Repetí `--cuit` y `--secret` para cada uno que ya tenía: el comando reemplaza el cliente y genera un token nuevo, que hay que volver a cargar en el MCP.
5. Si **todavía no tiene certificado**, se genera en ARCA. En homologación: «WSASS – Autogestión Certificados Homologación». En producción: «Administración de Certificados Digitales». Después se asocia al servicio `wsfe` (y a `ws_sr_padron_a5`) en «Administrador de Relaciones de Clave Fiscal». Ese trámite lo hace la persona en la web de ARCA; vos solo explicás los pasos.

## 2. Emitir una factura ("facturame")

### 2.1 Qué hay que saber

Preguntá lo que falte, en un solo mensaje:

- **A quién**: CUIT, DNI o «consumidor final». Con eso alcanza: el resto sale del paso 2.3.
- **Qué y cuánto**: descripción e importe, y si el importe **incluye IVA**.
- **Si es producto, servicio o las dos cosas.** Si es servicio, el período (por defecto, el mes en curso).

### 2.2 Datos del emisor

- `padron_get_taxpayer` con el CUIT de la sesión da la condición frente al IVA del emisor (ver 2.4). Guardala para el resto de la conversación.
- **Punto de venta**: `wsfe_get_points_of_sale`. Si hay uno solo, usalo. Si hay varios, preguntá. En homologación la lista puede venir vacía o traer solo puntos CAEA: preguntá, y si no saben, usá el 1.

### 2.3 Datos del receptor

No preguntes más de lo que te dieron:

- **Con DNI**: `doc_type` 96, el DNI en `doc_number` y condición 5 (consumidor final). No hace falta nada más.
- **Sin identificar**: `doc_type` 99, `doc_number` "0" y condición 5.
- **Con CUIT**: buscalo vos con `padron_get_taxpayer`; no le pidas a la persona los datos que da ARCA.
  - `datosGenerales.razonSocial`, o `nombre` + `apellido`, da el nombre. La condición sale de la tabla de 2.4.
  - `doc_type` 80 y el CUIT en `doc_number`.
  - Preguntá solo si ARCA no lo resuelve: si viene `errorConstancia`, mostrá sus `error`, usá el nombre que trae y preguntá la condición frente al IVA.

### 2.4 Condición frente al IVA, desde el padrón

Con `datosRegimenGeneral.impuesto` (solo los de `estadoImpuesto` "AC") y `datosMonotributo`:

| Dato del padrón | Condición (`vat_condition`) |
|---|---|
| hay `datosMonotributo` o impuesto 20 | 6 monotributo |
| impuesto 30 (IVA) | 1 responsable inscripto |
| impuesto 32 (IVA exento) | 4 exento |
| ninguno de los anteriores | 5 consumidor final |

Si el resultado te deja dudas, preguntá.

### 2.5 Qué comprobante

La letra válida es la que está en las dos listas a la vez: la que puede emitir el emisor y la que puede recibir el receptor.

| Emisor | Puede emitir |
|---|---|
| 1 responsable inscripto | A, B (M, si ARCA lo encuadró así) |
| 4 exento, 6 monotributo | C |

| Receptor | Puede recibir |
|---|---|
| 1 responsable inscripto, 6 monotributo | A, B, C |
| 4 exento, 5 consumidor final | B, C |

En la práctica:

- Un responsable inscripto le hace una **A** a un responsable inscripto o a un monotributista, y una **B** a un consumidor final o a un exento.
- Un monotributista o un exento siempre hace una **C**.

Códigos:

| | A | B | C | M |
|---|---|---|---|---|
| Factura | 1 | 6 | 11 | 51 |
| Nota de débito | 2 | 7 | 12 | 52 |
| Nota de crédito | 3 | 8 | 13 | 53 |
| Recibo | 4 | 9 | 15 | 54 |
| FCE MiPyME: factura, ND, NC | 201, 202, 203 | 206, 207, 208 | 211, 212, 213 | — |

`wsfe_get_receiver_vat_conditions(voucher_class=<letra>)` confirma contra ARCA qué condiciones acepta cada letra.

La FCE MiPyME corresponde cuando el receptor está obligado a recibirla y el importe supera el mínimo. Esta guía todavía no lo consulta: si la persona no la pide, emití la factura común.

### 2.6 Los importes

No hagas las cuentas: **las hace el server**. Vos solo decís si el importe incluye IVA.

- **A, B, M**: una entrada de `vat` por alícuota, con `rate_id` (5 = 21%, 4 = 10,5%, 6 = 27%, 3 = 0%) y:
  - `gross` si el importe **incluye IVA**: el server calcula neto e IVA y el total queda igual al importe;
  - `base` si el importe **no incluye IVA**: el server calcula el IVA.
  - No mandes `amount`, salvo que tengas un IVA ya calculado por otro sistema y quieras respetarlo.
- **C**: sin `vat`. El importe total va en `net`; la C no discrimina IVA.
- No gravado va en `untaxed` y exento en `exempt`, fuera del IVA.
- Otros tributos (percepciones, impuestos internos) van en `tributes`, con los códigos de `wsfe_get_tribute_types`.
- Moneda extranjera: `currency` (`wsfe_get_currencies`) y `currency_rate`.

Los importes que mostrás a la persona son los que devuelve `wsfe_build_voucher` (`totals` y `vat`), nunca una cuenta tuya.

### 2.7 Concepto y fechas

- `concept`: 1 productos, 2 servicios, 3 los dos.
- Con concepto 2 o 3: `service_from` y `service_to` (por defecto, del primero al último día del mes de la factura) y `payment_due` (por defecto, la fecha de la factura).
- `issue_date`: por defecto, hoy. ARCA acepta hasta 5 días antes o después para productos, y hasta 10 para servicios.
- `number`: no lo mandes. El server usa el último + 1.

### 2.8 Revisar y autorizar

1. `wsfe_build_voucher` con el comprobante. No manda nada: devuelve el número que va a usar, el nombre del tipo y los totales.
2. Mostrá un resumen corto:

   > **Factura B 0001-00003809** · Homologación
   > Emisor: GRANGY'S S.A. (30111111118)
   > Cliente: consumidor final
   > Neto $100,00 · IVA 21% $21,00 · **Total $121,00**
   > ¿La autorizo?

3. Solo con un sí explícito, `wsfe_authorize_voucher` con el **mismo** comprobante.
4. Resultado:
   - `approved: true`: mostrá el CAE, su vencimiento y el número.
   - `approved: false` (resultado R): mostrá `observations` y `errors` como los da ARCA, explicá qué hay que cambiar y no reintentes sin otra confirmación. Un rechazo no consume número.
   - Las `events` son avisos de ARCA: mostralos si hay.

## 3. Notas de crédito y de débito

Igual que una factura, con el código de la misma letra que el comprobante original. Además:

- `related`: el comprobante que corrigen: `voucher_type`, `pos`, `number` y `voucher_date`. Sacalos con `wsfe_get_voucher` del original (ver 4).
- Si no hay un comprobante puntual, el período que corrigen: `period_from` y `period_to`.
- Una nota de crédito por el total repite los importes del original.

## 4. Consultar comprobantes emitidos

ARCA no busca por cliente ni por fecha: devuelve **un comprobante por vez**, por punto de venta, tipo y número.

- **Uno puntual**: `wsfe_get_voucher(pos, voucher_type, number)`. Devuelve fecha, receptor, importes, CAE y su vencimiento.
- **El último**: `wsfe_get_last_voucher(pos, voucher_type)` da el número, y después `wsfe_get_voucher` lo trae.
- **Los últimos N**: con el último número, traelos de a uno hacia atrás (N, N-1, …).
  - Pedí confirmación antes de traer más de 10: cada uno es una consulta a ARCA.
  - Mostralos en una tabla: número, fecha, receptor, total, CAE.
- **De varios tipos** (por ejemplo, todas las facturas B y C): repetí por cada tipo.
- **«Las facturas de tal cliente» o «las de tal fecha»**: se recorre hacia atrás desde el último y se filtra, de a una. Avisá que puede llevar varias consultas y frená cuando la fecha ya quedó atrás: los números de un mismo tipo y punto de venta van en orden de fecha.
- Si ARCA dice que el comprobante no existe, ese número no está autorizado.

## Tablas de ARCA

Si dudás de un código, consultalo en vez de suponerlo:

- `wsfe_get_voucher_types`: tipos de comprobante
- `wsfe_get_document_types`: tipos de documento
- `wsfe_get_vat_rates`: alícuotas de IVA
- `wsfe_get_currencies`: monedas
- `wsfe_get_tribute_types`: tributos
- `wsfe_get_receiver_vat_conditions`: condiciones del receptor, filtradas por letra
