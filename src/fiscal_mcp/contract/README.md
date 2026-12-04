# Contrato

Lo que comparten todas las implementaciones (Python, Go). Si dos implementaciones arman el mismo XML con la misma entrada, son equivalentes.

- `services.yaml`: web services de ARCA, con su URL de producción y de homologación.
- `mappings/<servicio>.yaml`: cómo se arma el pedido de cada método y cómo se lee la respuesta.
- `document_types.yaml`: tipos de comprobante de ARCA con su letra y su clase (factura, nota de débito, nota de crédito), importados de `l10n_ar` de Odoo.
- `mappings_local/<servicio>.yaml`: mappings propios de este MCP que el módulo todavía no tiene. La importación no los toca. Cuando un mapping llega al módulo, se borra de acá; si está en los dos lados, el server no arranca.

Los pedidos y respuestas grabados en homologación, para las pruebas de contrato, están en `tests/fixtures/`.

Hoy `services.yaml` y `mappings/` se generan desde los datos del módulo de Odoo [`l10n_ar_fiscal_ws`](https://github.com/ingadhoc/odoo-argentina-ce/tree/20.0/l10n_ar_fiscal_ws). Mientras sea así, no se editan a mano: la próxima importación los pisa.

## Mapping

Cada mapping corresponde a un uso de un método del servicio:

| Clave | Qué es |
|---|---|
| `code` | nombre con que el código elige el mapping (`cae_request`, `last_invoice`…). Es único dentro del servicio |
| `method` | método SOAP (`FECAESolicitar`) |
| `auth_style` | cómo espera las credenciales el método (ver abajo) |
| `batch_limit` | cuántos comprobantes acepta en un pedido. Si falta, 1 |
| `batch_response_path` | dónde trae la respuesta un detalle por comprobante |
| `lines` | árbol de líneas |

Un mismo método puede tener dos mappings: el del pedido (`cae_request`) y el de la respuesta (`cae_response`).

`auth_style`:

- `block`: bloque `Auth` con `Token`, `Sign` y `Cuit`. Es el más común.
- `inline`: bloque `Auth` con los parámetros adentro (WSFEX, WSBFE).
- `request`: bloque `authRequest` (WSFECRED).
- `plain`: `token`, `sign` y `cuitRepresentada` sueltos (padrón).
- `none`: sin credenciales (los métodos dummy).

## Línea

| Clave | Qué es |
|---|---|
| `name` | nombre del campo tal como lo llama el servicio |
| `source` | de dónde sale el valor: `field`, `fixed`, `provider`, `extra` o `child` |
| `value` | según `source`: path del campo, valor fijo, nombre del provider o del parámetro |
| `format` | `str` (por defecto, se omite), `int`, `float2`, `float6`, `date`, `date_in`, `bool_sn`, `raw` |
| `condition_domain` | la línea se manda solo si el origen cumple el dominio |
| `condition` | expresión booleana, para lo que un dominio no expresa |
| `repeat_provider` | en una estructura anidada: provider que da la colección sobre la que se repiten los hijos |
| `is_list` | manda la estructura dentro de una lista |
| `batch_detail` | la estructura que se repite una vez por comprobante en un lote |
| `children` | líneas hijas, cuando `source` es `child` |

El orden de las líneas en el archivo es el orden en que se arman.

## Lo que todavía es de Odoo

El import es fiel al módulo, así que quedan cosas que solo tienen sentido sobre un registro de Odoo. Hay que resolverlas al definir la entrada de las tools:

- Los `field` son paths sobre `account.move` (`journal_id.l10n_ar_afip_pos_number`). En el MCP la entrada va a ser un modelo propio y hay que reescribir esos paths.
- Los `provider` son métodos `_l10n_ar_fiscal_provider_*` del modelo de Odoo. Hay que reimplementarlos como funciones registradas por nombre.
- `condition_domain` es un dominio de Odoo y `condition` se evalúa con `safe_eval`. Hace falta un evaluador acotado propio.
- Los mappings de respuesta escriben campos de Odoo (`l10n_ar_fiscal_auth_code`). En el MCP pasan a ser las claves de la respuesta de la tool.
