# Rewind: un dashboard estilo Wrapped, autoalojado y sobre datos musicales abiertos

*Caso de estudio · diciembre de 2026 · [English](CASE_STUDY.md)*

![Dashboard de Rewind](dashboard.png)

## En resumen

Rewind convierte tu historial de escucha de ListenBrainz en un dashboard de “tu año en música” con una interfaz inspirada en Persona 3 Reload, duraciones exactas de canciones, fotos de artistas y portadas, nueve tarjetas para compartir y una vista previa pública reciente para cualquier usuario público de ListenBrainz.

| | |
|---|---|
| **Stack** | FastAPI · Jinja2 + HTMX · Chart.js · SQLAlchemy 2 · PostgreSQL (Neon) · Alembic · Pillow · Playwright |
| **Hosting** | Render free (Docker, Virginia) + Neon free Postgres (us-east-1) + GitHub Actions |
| **Fuentes de datos** | ListenBrainz (listens + Export API), MusicBrainz, Deezer, iTunes Search, Cover Art Archive |
| **Código** | [github.com/tmko33/rewind](https://github.com/tmko33/rewind) · MIT |
| **Calidad** | 99 tests de pytest, ruff lint/format, migración Alembic + seed/smoke en PostgreSQL en CI |

## El problema: envidia de Wrapped y un paywall

Quería mi propio resumen de fin de año escuchando música: artistas favoritos, horas, rachas, un reloj de escucha y algo suficientemente bonito para compartir. En diciembre de 2026 eso se complicó por un motivo concreto: **Last.fm puso la lectura de su API detrás de Last.fm Pro**, mientras que scrobblear seguía siendo gratis. Scrapear no era una opción seria, y un resumen construido sobre una API de lectura cerrada siempre queda a un cambio de precios de romperse.

Además, Wrapped asume que el proveedor te da los datos y también la historia. Yo quería lo contrario: datos abiertos, código autoalojado, sin claves de API de pago y un resultado que pareciera un producto y no una exportación de CSV.

## Por qué ListenBrainz y MusicBrainz

ListenBrainz es la fuente de verdad para las escuchas. Tiene dos superficies útiles:

- un endpoint público de listens recientes, sin token para perfiles públicos;
- una Export API que devuelve el historial completo en un ZIP de archivos JSONL — esta sí requiere el token del usuario.

MusicBrainz acompaña como capa de metadatos abiertos: géneros/tags de artistas y duraciones de grabaciones, enlazados mediante MBIDs que ListenBrainz entrega en cada listen. Donde se acaban los metadatos abiertos, el pipeline usa Deezer y la API de iTunes Search como respaldo, sin claves.

El flujo de datos es de una sola dirección: **entran datos abiertos de escucha, sale un dashboard privado y una vista previa pública opcional**.

## Arquitectura

```mermaid
flowchart LR
    LB[ListenBrainz<br/>ZIP de exportación + listens] --> SYNC[Sync + importación<br/>dedupe por fingerprint SHA-1]
    CSV[Export CSV de Last.fm] --> SYNC
    SYNC --> DB[(PostgreSQL<br/>scrobbles · artists · tracks<br/>stats_cache · preview_cache<br/>media_blobs)]
    MB[MusicBrainz<br/>géneros + duraciones top] --> ENRICH[Enriquecimiento<br/>1 req/s + cachés]
    DZ[Deezer + iTunes Search<br/>duraciones restantes] --> ENRICH
    CAA[Cover Art Archive<br/>Deezer · iTunes] --> IMG[Descarga de imágenes<br/>JPEG redimensionado + media_blobs]
    ENRICH --> DB
    IMG --> DB
    DB --> STATS[Servicio de estadísticas<br/>año, rachas, sesiones, géneros]
    STATS --> WEB[Dashboard FastAPI + HTMX]
    STATS --> CARDS[9 tarjetas para compartir<br/>PNG en navegador + CLI Playwright]
    WEB --> PUBLIC[Vista previa pública reciente<br/>/explore · /u/{username}]
    GH[GitHub Actions<br/>refresh nocturno] --> DB
    WEB --> RENDER[Render free web service]
    PUBLIC --> RENDER
```

## Pipeline de datos

### Ingesta

`rewind export` consulta la Export API de ListenBrainz, descarga el ZIP una sola vez e importa `listens/YYYY/MM.jsonl` por lotes. `rewind sync` usa el endpoint público para actualizaciones incrementales y se detiene en la última marca de tiempo conocida. También se mantiene un importador de CSV de Last.fm como fuente de backfill.

La deduplicación usa un **fingerprint SHA-1** de usuario, timestamp, artista y canción. Eso hace que las importaciones repetidas sean idempotentes entre fuentes y permite fusionar metadatos parciales: el mismo listen que viene de la exportación, del sync incremental o de un CSV queda una sola vez.

### Géneros

Los géneros salen de MusicBrainz para los 150 artistas con más reproducciones en total **más los 20 mejores de cada año**, para que el top 10 anual no se quede con etiquetas vacías. Los nombres se comparan con variantes: quitar paréntesis y usar alias resuelve casos como `東京酒吐座(Tokyo Shoegazer)` → `Tokyo Shoegazer`. Si MusicBrainz no tiene géneros ni tags, se usa el género del álbum en iTunes como respaldo. El porcentaje de cada género reparte cada reproducción entre las etiquetas del artista.

### Duraciones exactas: la parte difícil

Un scrobble dice *qué* sonó y *cuándo*, pero no necesariamente cuánto duró la canción. Mi primer dashboard usaba 3:30 por defecto, y **el 85 % de las reproducciones quedaban estimadas** — demasiado impreciso para post-rock y shoegaze con temas largos. La solución fue un resolvedor por capas, con caché por track:

1. **Metadatos de ListenBrainz** cuando el listen trae duración.
2. **MusicBrainz** para las 300 canciones más reproducidas (1 petición por segundo), tanto por el MBID de grabación guardado como mediante búsqueda de artista/grabación cuando no hay MBID.
3. **Deezer**: primero el tracklist del álbum (una búsqueda cubre todo un disco), después búsqueda estricta de canción; se aceptan variantes de título con paréntesis como “album version”.
4. **iTunes Search** con coincidencia estricta de artista, título y álbum.
5. **Mediana del artista** de sus duraciones exactas como última estimación, y 3:30 solo si el artista no tiene ninguna canción exacta.

Las canciones se procesan en lotes y se marcan con `duration_checked_at`, así el backfill se puede retomar. `rewind enrich --all-durations` recorre todas las pendientes; `--retry-unresolved` revisita las que ya se habían comprobado sin éxito y activa la búsqueda de artista/grabación en MusicBrainz. El dashboard muestra **“exact for X% of scrobbles”** y la API JSON expone `duration_coverage`.

En la práctica, la primera pasada completa resolvió cerca del 15 % de las reproducciones de 2026 con metadatos y MusicBrainz. El backfill multifuente y un reintento dirigido con MusicBrainz (pausado tras 480 de 1.192 canciones sin resolver al alcanzar el objetivo de cobertura) elevaron la cobertura exacta al **91,7 % histórico** y al **92,0 % en 2026**, con versiones alternativas y metadatos japoneses sin MBID concentrando la mayoría de los fallos restantes. El reintento es retomable: las canciones sin resolver conservan su marca de comprobación y `rewind enrich --all-durations --retry-unresolved` continúa donde se quedó; los MBID de MusicBrainz hacen el trabajo pesado donde el título romanizado no coincide.

## Diseño: Persona 3 Reload, no otro dashboard de Bootstrap

El lenguaje visual es deliberado: paneles cobalto y cian, esquinas recortadas, tipografía condensada en itálica, esquinas de semitono y un hero con el arte de Persona 3 Reload. El objetivo era “un proyecto fan con identidad fuerte”, no una plantilla genérica de analítica.

Tres decisiones de interfaz salieron de usarlo:

- El **reloj de escucha** empezó como un heatmap 7×24 que era difícil de leer en el móvil. Terminó como un gráfico de barras por hora, un desglose por día de la semana y una frase en lenguaje claro (“You press play most on Sunday around 00:00”). Cambiar la zona horaria a `America/Bogota` hizo que todo el dashboard dijera la verdad sobre cuándo escucho.
- Las fotos de artistas y las portadas vienen del Cover Art Archive (usando el `caa_id`), luego de Deezer e iTunes. El arte también se guarda en Postgres (`media_blobs`) porque los hosts gratuitos tienen sistemas de archivos efímeros.
- Las **tarjetas para compartir** mantienen el mismo sistema de diseño. Hay nueve: resumen vertical, resumen cuadrado, top artistas, top canciones, top álbumes, géneros, reloj de escucha, el año en números y una tarjeta Open Graph. Fotos, portadas y fuentes van incrustadas como data URIs, así que cada tarjeta es un HTML autocontenido.

## Rendimiento: hacer que la página se sienta rápida

La primera versión en vivo no era rápida. Las mediciones encontraron tres causas distintas:

1. **El servicio gratuito de Render duerme a los 15 minutos** sin tráfico, y la primera petición puede tardar 30–60 s en despertarlo.
2. **Cada petición recalculaba las estadísticas** desde ~90 000 scrobbles, incluso en `/api/stats/{year}` y las tarjetas. En la CPU fraccionada de Render eso tomaba 9–11 s.
3. **El arte pesaba más de lo necesario**: las 26 imágenes del dashboard sumaban 4,6 MB y cada `/media` consultaba Postgres.

Las soluciones fueron prácticas:

- **Caché de estadísticas precalculadas:** `rewind refresh` escribe JSON por año en `stats_cache`; el dashboard, la API y las tarjetas leen esa caché. Medido en vivo: página en caliente **0,18 s**, cambio de año **0,32 s**, API **0,17 s**; la primera petición tras un despliegue bajó a 1,59 s desde 9–11 s.
- **Pipeline de imágenes:** Pillow redimensiona artistas a 320 px y portadas a 480 px, las recodifica como JPEG progresivo y las copia a `media_blobs`. Las 88 imágenes pasaron de **11,75 MB a 2,81 MB**; las 26 del dashboard, de **4,6 MB a 0,85 MB**. `/media` revisa primero el archivo local, luego una caché de blobs en el proceso y por último Postgres, con cabeceras de caché del navegador (24 h para media, 7 días para fuentes/arte, 1 h para CSS/JS).
- **Keepalive eliminado a propósito:** un workflow de GitHub Actions haciendo ping a `/healthz` parecía tentador, pero los workflows programados se limitan y mantener despierta una instancia gratis 24/7 consume casi las 750 horas gratuitas al mes. Lo quité y acepté arranques lentos ocasionales en vez de añadir una dependencia poco fiable.

La lección: “la página es lenta” casi nunca es una sola cosa. Aquí era arranque en frío + recálculo en CPU + peso de la respuesta, y solo una de las tres era la sospechosa obvia.

## Tarjetas para compartir sin servidor de navegador

El render con Playwright sigue disponible en la CLI (`rewind cards`, usando el Microsoft Edge instalado; sin descargar Chromium). Para la web desplegada, correr Chromium headless en un contenedor gratuito de 512 MB no era atractivo.

En su lugar, `/cards/{year}/{template}` genera un HTML autocontenido. El panel “Share” del dashboard abre un iframe oculto, envía un mensaje `rewind:export`, y la página de la tarjeta usa la librería vendorizada [`html-to-image`](https://github.com/bubkoo/html-to-image) para rasterizar su propio DOM con `toPng` y devuelve la data URL para descargar. Lo verifiqué en el Render en vivo con Playwright y Edge: **Square recap** se descargó como PNG de 1080×1080 y **Top tracks** como 1080×1920, con estado visual y sin errores de consola.

![Panel Share](share-panel.png)

## Vista previa pública: cualquier usuario, con un límite honesto

La idea más pedida era “que cada persona vea su wrap con solo poner su usuario”. La API pública de ListenBrainz solo permite eso hasta cierto punto: pagina listens, pero el historial completo está pensado para la Export API, que exige el token del propio usuario.

El compromiso es `/explore` y `/u/{username}`:

- trae como máximo **10 páginas / 10 000 listens** del endpoint público (sin token ni credenciales);
- calcula la vista previa en el servidor y cachea **solo estadísticas agregadas** en `preview_cache` durante 18 horas;
- limita las peticiones por IP (ventana deslizante en memoria, 30/min por defecto);
- la etiqueta claramente como **Recent preview** — listens más recientes, no un año completo — y muestra la cantidad traída y el rango en UTC;
- usa URLs del Cover Art Archive para portadas sin guardar blobs de terceros, con fallback a iniciales;
- mantiene `/`, `/api/*` y `/cards/*` detrás de Basic Auth opcional; `/explore` y `/u/*` son públicas.

Una vista previa en caché responde en menos de un segundo. La primera vez trajo 10 páginas en unos 18 segundos en mis pruebas, aceptable para una utilidad pública cacheada pero no instantáneo; el flujo completo por token (el usuario entrega su token, un job exporta en segundo plano y solo se guardan estadísticas) queda como siguiente paso, no como promesa de esta versión.

![Página Explore](explore.png)

## Despliegue y operación

La app corre como servicio web Docker en el plan gratuito de Render en Virginia:

- El `Dockerfile` ejecuta `alembic upgrade head` y luego uvicorn en `${PORT:-8000}`.
- `render.yaml` es el Blueprint: health check `/healthz`, configuración de auto-deploy y variables para `DATABASE_URL`, `REWIND_USER`, `REWIND_TIMEZONE` y Basic Auth opcional.
- Postgres vive en **Neon** (gratis, us-east-1) porque el Postgres gratuito de Render expira a los 30 días. El arte se copia a `media_blobs` para que las imágenes sobrevivan a reinicios del contenedor efímero.
- **GitHub Actions** tiene dos workflows: CI en push/PR (servicio Postgres, migraciones, seed/smoke, 99 tests) y un sync nocturno a las 05:00 UTC (00:00 en Bogotá). El job nocturno reintenta el sync incremental (la API pública de ListenBrainz a veces devuelve un desafío HTML anti-bot a IPs de datacenter) y luego siempre ejecuta `rewind refresh --skip-sync`, de modo que enriquecimiento, imágenes y caché de estadísticas se actualizan igual con una anotación de advertencia. Los secretos (`DATABASE_URL`, `LISTENBRAINZ_TOKEN`) y variables (`REWIND_USER`, `REWIND_TIMEZONE`) mantienen las credenciales fuera del código y fuera de Render.
- `rewind refresh` es el pipeline en un comando: export completo opcional → sync incremental → géneros + lote de duraciones → imágenes → caché de estadísticas. El disparo manual permite `full_export` y `all_durations` para arranque o reparación.

## Resultados y lecciones

- **Datos personales:** 87 486 scrobbles históricos (45 112 en 2025 y 42 374 en 2026 al medir); artista top TK from Ling tosite sigure; género top rock.
- **Cobertura de duraciones:** del 15,3 % exacto en 2026 al **92,0 % en 2026** y **91,7 % histórico** tras el backfill multifuente y el reintento con MusicBrainz.
- **Velocidad:** dashboard en caliente 0,18 s; API 0,17 s; peso del arte reducido ~80 %.
- **Compartir:** 9 plantillas; exportación PNG en navegador verificada a 1080×1080 y 1080×1920.
- **Vista previa pública:** cualquier usuario público vía `/u/{username}`, caché 18 h, solo agregados.
- **Ingeniería:** 99 tests, ruff limpio, migraciones en Postgres, build Docker verificado, CI verde.

Lo que le diría a otro desarrollador construyendo sobre APIs musicales abiertas:

1. **Diseña una cadena de respaldos.** El matching estricto es genial hasta que un título dice “(album version)” o un artista está en otro alfabeto. La identidad (MBIDs) gana al matching de cadenas.
2. **Cachea en la capa correcta.** Cachear imágenes no bastó; cachear el JSON de estadísticas fue lo que hizo que la app se sintiera inmediata.
3. **Mide la plataforma.** “Es lento” era el sueño de Render, el cálculo en Python y el tamaño de la respuesta a la vez.
4. **Sé explícito con los límites de datos.** Una vista previa que dice “los 10 000 listens más recientes” es más confiable que llamar año completo a un historial parcial.
5. **Mantén los secretos fuera del servidor que sirve HTML.** El token de ListenBrainz vive en GitHub Actions, no en el servicio web de Render.

## Qué sigue

- Wrap de año completo por token para cualquier usuario (job de exportación en segundo plano, estadísticas agregadas, sin conservar listens crudos).
- Endpoint de PNG Open Graph en vivo desde el renderizador de tarjetas.
- Más comparaciones por año y resúmenes multianuales.
- Comparación con amigos y una cuenta demo para visitantes sin perfil de ListenBrainz.

El proyecto es deliberadamente pequeño: una app FastAPI, una base Postgres, un workflow nocturno y mucho cuidado con lo que pasa entre una respuesta de API abierta y el momento en que alguien sonríe viendo su propio reloj de escucha.
