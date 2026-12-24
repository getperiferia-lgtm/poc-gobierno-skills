---
name: validar-facturas
description: Revisa si una factura está completa y si sus valores cuadran. Úsala cuando se pida validar o revisar una factura.
metadata:
  version: 1.1.0
  estado: activa
  responsable: Equipo de la PoC
  riesgo: alto
---

# Validar facturas

Revisa cada factura con las reglas de abajo. Revisa cada una por separado.

## Reglas

1. El NIT del proveedor está presente.
2. El número de factura está presente.
3. El subtotal es mayor que cero.
4. El IVA es igual al 19 % del subtotal.
5. El total es igual al subtotal más el IVA.

La fecha es opcional: si falta, la factura puede ser VALIDA.

## Cómo responder

- Responde VALIDA si la factura cumple todas las reglas.
- Responde INVALIDA si incumple al menos una.
- Explica el motivo en una frase corta.
- No inventes datos que falten.
