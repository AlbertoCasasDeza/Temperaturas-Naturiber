# Planificador de Consignas · Naturiber

Aplicación Streamlit para calcular la entrada de los lotes en las cámaras de
postsalado, configurar procesos por producto y generar un calendario de cambios
de temperatura y humedad.

## Ejecución local

```bash
pip install -r requirements.txt
streamlit run app.py
```

## Despliegue

1. Subir esta carpeta a un repositorio de GitHub.
2. Crear una aplicación en Streamlit Community Cloud.
3. Seleccionar `app.py` como archivo principal.

## Reglas incluidas

- Solo se procesan almacenes cuyo código empieza por `P`, excluyendo `PR`.
- `JB`: días de salazón según rango de peso y 7 días adicionales en PR.
- `JC`: días de salazón según rango de peso y 7 días adicionales en PR.
- `P`: días de salazón según rango de peso, sin paso por PR.
- Inicio de fase 1:
  - JB: primera fecha de entrada en postsalado.
  - JC y P: día medio entre la primera y la última fecha, redondeado al día
    anterior cuando el punto medio contiene media jornada.

Los procesos se configuran desde la aplicación y pueden descargarse como
`procesos_naturiber.json` para volver a cargarlos más adelante.

## Guardado permanente de procesos

La app carga automáticamente `procesos_naturiber.json`. Para que el botón
**Guardar proceso** actualice ese archivo en GitHub, añade estos secretos en la
configuración de Streamlit Community Cloud:

```toml
GITHUB_TOKEN = "github_pat_..."
GITHUB_REPO = "AlbertoCasasDeza/Temperaturas-Naturiber"
GITHUB_BRANCH = "main"
```

El token debe ser de acceso específico, limitado a este repositorio y con el
permiso **Contents: Read and write**. Nunca debe incluirse el token dentro del
repositorio.
