# Discogs: colección y lista de deseos

La cuenta de Discogs de Hugo (`usuario-discogs`) guarda sus **vinilos** (colección) y los que quiere comprar (lista de deseos, *wantlist*). Se consulta y modifica por la API desde srv3. Todavía no la usa ningún servicio: solo se usa a petición, desde una sesión. Idea pendiente: que el reconocimiento del tocadiscos deduzca el disco a partir de la colección ([issue #5](https://github.com/sanchon/microserver/issues/5)).

## Acceso

- API: `https://api.discogs.com`. Token personal en `.env` como `DISCOGS_TOKEN`, que se usa en la cabecera `Authorization: Discogs token=…`. Se genera o regenera en https://www.discogs.com/settings/developers.
- Hay que mandar siempre un `User-Agent` propio y genérico (p. ej. `HomelabVinilo/1.0`, sin datos personales); sin él, la API rechaza la petición.
- La colección es **privada**: sin token da «You are not allowed to view this resource».
- Límite: 60 peticiones por minuto con token y 25 sin él. Para ir con margen, dejar ~1 s entre peticiones.

```bash
T=$(grep -m1 '^DISCOGS_TOKEN=' ~/microserver/.env | cut -d= -f2-)
dc() { curl -s -A "HomelabVinilo/1.0" -H "Authorization: Discogs token=$T" "https://api.discogs.com$1"; }
dc /oauth/identity                                                     # comprueba el token (username)
dc '/users/usuario-discogs/collection/folders/0/releases?per_page=100'   # colección (paginada)
dc '/users/usuario-discogs/wants?per_page=100'                            # lista de deseos
dc '/database/search?q=Golpes+Bajos+Devocionario&type=master'          # buscar (exige token)
dc '/masters/785676/versions?format=Vinyl&per_page=100'                # ediciones de un disco
dc '/marketplace/stats/1186933?curr_abbr=EUR'                          # copias a la venta y precio mínimo
dc '/releases/1186933/rating'                                          # nota de la comunidad
curl -s -X PUT    -A "HomelabVinilo/1.0" -H "Authorization: Discogs token=$T" https://api.discogs.com/users/usuario-discogs/wants/<release_id>   # añadir a deseos (201)
curl -s -X DELETE -A "HomelabVinilo/1.0" -H "Authorization: Discogs token=$T" https://api.discogs.com/users/usuario-discogs/wants/<release_id>   # quitar (204)
```

No imprimir `$T` ni hacer `set -a; . .env` (ver [`docs/seguridad/secretos.md`](../docs/seguridad/secretos.md)).

## Conceptos

- **Master**: el disco en abstracto (p. ej. *Love Over Gold*). **Release**: una edición concreta (país, sello, año y formato). La lista de deseos y la colección guardan **releases**, no masters.
- Para elegir una edición: `masters/<id>/versions?format=Vinyl` y descartar las que llevan `Unofficial Release` (piratas) o `Promo` en `format`. `stats.community.in_collection` indica lo extendida que está una edición.

## Trampas

- **La lista de deseos tarda ~1 min en reflejar los cambios**: justo después de un `PUT`/`DELETE`, el `GET` da un recuento a medias. Esperar antes de comprobar.
- `marketplace/stats` da el precio **mínimo mundial, de cualquier estado y sin envío**. La API no devuelve los anuncios de una edición ni los portes.
- La web del mercado (`discogs.com/sell/...`) devuelve 403 de Cloudflare tanto a `curl` como a WebFetch: el detalle de vendedores, estado y portes lo mira Hugo en el navegador.
- La nota (`/rating`) valora sobre todo el disco, no el prensaje. La API no expone las reseñas.
- `basic_information.year` de una release puede ser `0` (año desconocido).

## Criterio de Hugo al comprar

No busca ediciones audiófilas: busca joyas algo olvidadas y el ritual de poner el disco. Por eso se eligen ediciones normales y asequibles (original de la época de segunda mano, o reedición europea) que tengan copias a la venta.
