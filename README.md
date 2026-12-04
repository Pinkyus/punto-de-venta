# Punto de venta

Etapa 1: artículos, stock, ventas, número de pedido y totales del día.
Corre entero en este PC, sin internet y sin servicios de pago.

## Arrancar

Si está marcado **Iniciar con Windows** (ver más abajo), no hay que hacer
nada: al encender el PC aparece un icono verde con un **$** junto al reloj
y la caja ya está lista. Doble clic en el icono abre la caja; clic derecho
abre el menú.

- Caja: `http://localhost:8000`
- Pantalla de pedidos: `http://localhost:8000/pedidos`
- Turno: `http://localhost:8000/turno`
- Artículos: `http://localhost:8000/articulos`

Si no está el icono, doble clic en **`iniciar-oculto.cmd`**: arranca sin
ventana y deja el icono. `iniciar.cmd` es la forma antigua, con ventana
negra: sirve para ver qué pasa cuando algo falla, pero si cierras esa
ventana se cae la caja.

### El icono junto al reloj

Windows 11 esconde los iconos nuevos detrás de la flechita **^** de la
barra. Para tenerlo siempre a la vista, arrástralo desde ahí hasta la
barra, una sola vez.

El color dice cómo está:

- **Verde**: funcionando.
- **Ámbar**: arrancando o levantándose después de una caída.
- **Gris**: detenido.

Y el menú (clic derecho):

- **Abrir la caja / Pantalla de pedidos / Turno / Artículos**: abre esa
  pantalla en el navegador.
- **Reiniciar el servidor**: cierra ordenado (con respaldo) y vuelve a
  arrancar. Para cuando algo se ve raro.
- **Ver registro**: qué hizo el vigilante y por qué (caídas, reinicios).
- **Abrir carpeta de datos**: donde están la base, los respaldos y los
  registros.
- **Iniciar con Windows**: marcado, arranca solo al encender el PC. Se
  puede quitar desde aquí mismo o desde Configuración > Aplicaciones >
  Inicio, donde sale como "Punto de venta".
- **Salir**: cierra todo. Pide confirmación porque la caja deja de
  funcionar.

### El vigilante

Lo que hay detrás del icono es un vigilante: lanza el servidor escondido
y cada 5 segundos le pregunta si sigue vivo. Si el servidor se cierra
solo o deja de contestar durante 15 segundos, lo cierra y lo levanta de
nuevo, avisando con una notificación. Si se sigue cayendo, reintenta cada
vez más espaciado (2, 4, 8… hasta 60 segundos) para no ahogar el PC, y
anota en `vigilante.log` las últimas líneas del servidor para que se vea
la causa.

Si arrancas el servidor a mano con `iniciar.cmd` teniendo el vigilante
abierto, el vigilante lo nota, no lanza otro, y el icono dice *"lo inició
otra ventana"*. Y al revés: `iniciar.cmd` con el vigilante corriendo
avisa que ya hay uno y se cierra.

Desde una consola, `python vigilante.py salir` cierra todo igual que el
menú. Solo puede haber un vigilante a la vez: un segundo doble clic avisa
y no abre otro.

## Primero: cargar artículos

Entra a *Artículos* y crea lo que vendes. Dos casillas importan:

- **Controlar stock** — desmárcala para cosas que preparas al momento y no
  tienen existencias que contar (un café, por ejemplo).
- **Se prepara** — marca esto solo en lo que el cliente tiene que esperar.

Esa segunda casilla es la que decide si una venta genera número de pedido.
Si alguien lleva únicamente cosas de estantería no se le da número, porque
no hay nada que esperar. Si lleva aunque sea un artículo que se prepara,
la venta entera recibe un número.

## Opciones de un producto

Un waffle no es un solo producto: lleva una base, y según la base, unas
frutas u otras. Eso se arma como un **árbol de opciones**:

```
Waffle  $3.500
├─ Base                     se combinan · opcional
│  ├─ Manjar
│  │  └─ Fruta              aparece al marcar Manjar
│  │     ├─ Frutilla  +$600
│  │     └─ Plátano   +$500
│  ├─ Nutella  +$900
│  │  └─ Extra              aparece al marcar Nutella
│  │     └─ Helado    +$1.200
│  └─ Chocolate  +$700
└─ Tamaño                   solo una · obligatorio
   ├─ Normal
   └─ Grande  +$1.500
```

**El árbol dice qué aparece, no qué se excluye.** Marcar Manjar despliega sus
frutas; desmarcarlo las cierra y descarta lo que hubiera dentro. Pero manjar y
nutella se pueden marcar juntos, y frutilla y plátano también: por defecto
todo se combina y nada es obligatorio.

Si un grupo concreto sí tiene que ser excluyente —un tamaño, por ejemplo—
se configura como "elegir solo una" y, si hace falta, "obligatorio".

### Cómo se arma

En *Artículos*, botón **Opciones**:

1. Abajo, crea un grupo de primer nivel (*Base*). Por defecto es
   combinable y opcional.
2. Dentro del grupo agrega sus opciones, con precio extra o sin él.
3. Junto a cada opción hay un **+ subgrupo**: crea un grupo que aparecerá
   solo cuando esa opción esté marcada. Le pones nombre (*Fruta*) y le
   agregas sus opciones.
4. Se puede anidar todo lo que haga falta: una fruta podría a su vez tener
   su propio subgrupo.

Borrar una opción se lleva todo lo que colgaba de ella. Borrar un grupo, lo
mismo. Las ventas ya hechas no cambian.

### Al vender

Los artículos con opciones llevan la etiqueta **a elegir**. Al agregarlos se
abre el selector: marcas una opción y sus subgrupos se despliegan sangrados
debajo. El precio se actualiza mientras marcas. Enter agrega, Escape cancela.

**Dos waffles con distinta combinación son dos líneas distintas** en la
venta. Si son idénticos, se suman en una sola.

### Dónde aparece lo elegido

Se muestra como `Manjar › Frutilla, Plátano · Nutella › Helado`: cada base
seguida de lo que se eligió debajo.

- En el carrito, bajo el nombre del artículo.
- **En la pantalla de pedidos**, debajo de cada artículo pero **una opción
  por línea** (Manjar / Plátano / sí), que se lee más rápido de pie que una
  frase. Lo que cuelga de una opción va sangrado con `›` debajo de ella.
  Sin esto quien prepara no sabría de qué es cada waffle.
- En la venta guardada, con su grupo, su padre y el precio extra cobrado.

### Reglas que el servidor hace cumplir

El precio y las reglas se comprueban **siempre en el servidor**, no en la
pantalla. No sirve retocar el navegador para cobrarse un helado gratis. En
concreto rechaza:

- Una opción de un subgrupo sin haber marcado la opción de la que depende.
- Dos opciones en un grupo de "solo una".
- Un grupo obligatorio sin nada marcado.
- Opciones que pertenecen a otro artículo.

### Stock en una opción

Por defecto las opciones **no cuentan stock**: vender un waffle de nutella no
rebaja un frasco de nutella, eso es inventario por ingrediente y es otro
problema.

Pero hay un caso donde la opción *es* la unidad: un artículo **Bebestibles**
a $0 con un grupo *Bebida* de "elegir solo una, obligatorio", y cada bebida
como opción con su precio (Coca lata +1.500, Monster +2.500...). Ahí lo que
se cuenta son las latas. Para eso, cada opción puede llevar su propio stock:

- Al crear la opción, marca la casilla **stock** y pon las unidades.
- Una opción que ya existe: botón **contar stock** y escribes cuántas hay.
- Para reponer: **+ Stock** junto a la opción, igual que en los artículos.

Con eso, cada venta descuenta tantas unidades como lleve la línea (2
Bebestibles › Coca lata = 2 latas), anular las devuelve, y en la caja el
selector muestra cuántas quedan y marca **sin stock** en rojo cuando no
queda ninguna — se puede vender igual, como con los artículos. Cada cambio
queda anotado como movimiento, con su venta.

Si borras una opción con ventas, las ventas viejas siguen diciendo qué se
vendió: solo pierden el enlace al stock.

## Vender

La caja está pensada para el teclado, que es más rápido que el ratón:

| Tecla | Qué hace |
|---|---|
| Escribir | Busca por nombre o código |
| ↑ ↓ | Moverse por los resultados |
| Enter | Agregar el artículo marcado |
| F1 | Cobrar en efectivo |
| F2 | Cobrar con débito |
| F3 | Cobrar con crédito |
| Esc | Limpiar la búsqueda |

En efectivo, un clic en el billete con que paga el cliente (**$1.000,
$2.000, $5.000, $10.000, $20.000** o **Justo**) deja el monto puesto y muestra
el vuelto al tiro, antes de cobrar: total $4.000, clic en $20.000 → *Vuelto
$16.000*. Los billetes que no alcanzan aparecen apagados. También puedes
escribir el monto a mano (por ejemplo dos billetes: 25000) y el vuelto se
recalcula mientras tecleas; si falta plata lo dice en rojo. Si lo dejas
vacío, cobra sin calcular nada. Enter cobra.

Al terminar aparece el número de pedido en grande y el vuelto. Enter cierra
y ya está lista la siguiente venta.

## Pantalla de pedidos

**Es para que la vea el cliente.** Por eso no tiene ninguna instrucción en
pantalla, ni tiempos de espera, ni avisos de que algo va lento. Solo dos
columnas y números grandes:

- **En preparación** — en gris, discreto.
- **Listos para retirar** — en verde y más grande, que es lo que el cliente
  está buscando.

Cada tarjeta lleva el **número en la esquina superior izquierda**, el
artículo centrado arriba y, debajo, cada opción elegida en su propia línea:

```
 3
        Waflee
        Manjar
        Plátano
        sí
```

Si la venta trae dos artículos que se preparan, van uno bajo otro separados
por una línea fina.

Se abre **sola en una ventana aparte** la primera vez que una venta genera
número de pedido. Arrástrala a tu segundo monitor y déjala ahí: las
siguientes ventas entran en esa misma ventana. También puedes abrirla desde
el enlace *Pantalla de pedidos*. Si el navegador la bloquea la primera vez,
permite las ventanas emergentes para `localhost`.

### Cómo se maneja (esto no sale en pantalla)

- **Clic en un pedido gris** → pasa a verde, listo para retirar.
- **Clic en uno verde** → entregado, desaparece.
- Si te equivocas, abajo a la izquierda aparece un *deshacer* muy pequeño
  durante 8 segundos.
- **Tecla `F`** → pantalla completa, y otra vez para salir.

Los tamaños se ajustan solos al monitor, así que en un televisor grande los
números crecen en lugar de quedarse chicos en una esquina.

**Solo muestra lo que se prepara.** Si alguien compró un café y una bebida de
la nevera, en la pantalla sale únicamente el café: la bebida ya se la llevó.

Se refresca sola cada 3 segundos, y solo redibuja cuando algo cambió — así el
tablero no parpadea delante del cliente. Si pierde contacto con el servidor
aparece un aviso mínimo abajo a la derecha.

## Turnos e informes

Un **turno** es una caja que se abre con un fondo y se cierra contando. Puede
haber varios al día —mañana y tarde, o uno por persona— y solo uno abierto a
la vez. **Al cerrar cada turno sale su informe.**

Todo en *Turno*, desde la pantalla de venta.

### Abrir

Declaras el fondo inicial: el sencillo que dejas en el cajón para dar vuelto.
Sin ese número el cierre no puede cuadrar.

Si alguien vende sin haber abierto turno, **la venta no se rechaza**: se abre
uno solo, con fondo cero, y queda marcado como *automático* en ámbar. Se
corrige el fondo en cualquier momento mientras el turno siga abierto.

### Durante el turno

Anota las entradas y salidas de efectivo que no son ventas: un retiro al
banco, pagarle al proveedor, reponer sencillo. Sin esto, el primer retiro
descuadra todo y dejas de confiar en el sistema.

La caja muestra arriba qué turno está abierto y desde cuándo; si no hay
ninguno, lo dice en ámbar.

### Cerrar

Cuentas la plata y escribes el total. El sistema calcula:

```
fondo inicial + ventas en efectivo + ingresos - retiros = lo que debería haber
```

A propósito, **no te muestra cuánto espera hasta que escribes tu conteo**: si
lo vieras antes, es muy fácil "ajustar" lo que cuentas sin darte cuenta.

Débito y crédito van aparte y **no entran en el cajón** — esa plata llega
después y con comisión.

Una anulación cae en el turno **abierto en ese momento**, no en el de la venta
original: si anulas mañana una venta de hoy, es la caja de mañana la que
devuelve la plata.

### El informe

Sale al cerrar, y se puede volver a ver desde *Turnos anteriores*. Trae:

- **Cuadre**: contado, esperado, diferencia y la nota.
- **Ventas**: cantidad, total, ticket promedio, anuladas, y por medio de pago.
- **Más vendidos**, por unidades y por plata, ya descontadas las anulaciones.
- **Opciones más pedidas** — qué relleno se lleva más.
- **Pedidos**: cuántos, cuánto tardaron en promedio en estar listos, el más
  lento, y si quedó alguno sin entregar.
- **Movimientos de caja** del turno.
- **Detalle de ventas en orden**, con hora, pedido, medio y total: la lista
  para teclear en el portal del SII sin buscar.

**Imprimir / PDF** usa la impresión del navegador: sirve con cualquier
impresora normal o para guardar el PDF. **Descargar Excel** baja un CSV con
cada línea de cada venta, incluidas las opciones — es lo que te va a pedir el
contador.

El informe no se guarda como texto: se calcula cada vez a partir de las
ventas. Si un día se corrige algo, el informe lo refleja.

## Avisos por WhatsApp

Cuando un pedido queda listo, el sistema le puede mandar un WhatsApp al
cliente: **"¡Tu pedido 12 está listo!"**. Se abre en el navegador desde el
enlace **WhatsApp** de la caja, o desde el menú del icono junto al reloj.

### Cómo conecta (y una advertencia)

Usa una cuenta de WhatsApp **normal**, vinculada como cuando abres WhatsApp
en el computador (se escanea un código una vez). No es la vía oficial de
Meta: es gratis y sin trámite, pero **va contra las condiciones de WhatsApp
y el número se puede bloquear**. Por eso:

- Usa un **chip aparte**, nunca el número principal del negocio. En el mismo
  celular puedes tener tu WhatsApp y, con el segundo chip, WhatsApp Business.
- Si algún día lo bloquean, pones otro chip, escaneas el código de nuevo en
  la pantalla de WhatsApp, y la caja sigue igual. El cliente no necesita
  guardar ese número.

### Vincular

1. Abre la pantalla **WhatsApp**. Aparece un código.
2. En el celular del chip aparte: WhatsApp → **Dispositivos vinculados** →
   **Vincular un dispositivo**, y apunta al código.
3. La pantalla cambia sola a "Conectado". Listo, una sola vez.

### Dos formas de que llegue el aviso

- **La cajera anota el número.** Al cobrar un pedido, debajo del número de
  pedido aparece un campo para el celular. Es opcional: se salta con Enter.
  Si lo llenas, cuando marques el pedido como listo, el aviso sale solo.
- **El cliente escanea un código en el mostrador.** En la pantalla de
  WhatsApp hay un segundo código ("¿Te avisamos cuando esté listo?") que se
  puede imprimir y dejar en la caja. Le abre WhatsApp con "Pedido " escrito;
  el cliente agrega el número del papelito y manda. Con eso queda anotado sin
  teclear nada, y si además activas "Mostrar el código en la pantalla de
  pedidos", aparece también en el televisor de los clientes.

Si el pedido ya estaba listo cuando el cliente escribe, se le contesta al
tiro. Si escribe un número que no existe o ya se entregó, también se le dice.

### Nunca traba la caja

El aviso se manda en segundo plano. Si WhatsApp está caído, reintenta un
rato y, si no se puede, lo da por perdido y lo deja anotado como fallido en
la lista de "Avisos de hoy" — pero la venta nunca se detiene por esto.

### El número es dato del cliente

Se guarda solo mientras sirve. Al **entregar** el pedido, o pasadas 12 horas,
el número se **enmascara** (queda como +56 9 **** 5678) y ya no se puede leer
entero. En el informe del turno se cuenta cuántos avisos salieron y cuántos
fallaron, sin exponer números.

### Textos

Todos los mensajes se pueden cambiar desde la pantalla de WhatsApp (donde
diga `{numero}` se pone el número de pedido).

### Qué necesita en el equipo

Node.js (se instaló en `%LOCALAPPDATA%\Programs\nodejs`) y unas librerías
que el propio sistema instala solas la primera vez. El servicio de WhatsApp
lo levanta y lo vigila el punto de venta, igual que al servidor; su registro
está en `whatsapp.log`, en la carpeta de datos. Para apagar los avisos en un
arranque puntual: `set POS_WSP=0` antes de `python app.py`.

## Cómo se guardan las cosas

Tres decisiones que conviene que conozcas, porque no son obvias:

**Una venta nunca se edita ni se borra.** Anular genera una venta nueva,
espejo y en negativo, apuntando a la original. Las dos quedan en la base y
se cancelan entre sí. Por eso los totales siempre cuadran con lo que
realmente pasó, y se puede reconstruir cualquier día.

**Cada línea guarda copia del nombre y el precio del momento.** Si mañana
subes el precio del café, las ventas de ayer siguen mostrando lo que
cobraste ayer.

**La plata se guarda en pesos enteros**, nunca con decimales. El peso no
tiene centavos y usar decimales termina en descuadres de a uno.

**Los artículos no se borran, se desactivan.** Desaparecen de la caja pero
las ventas viejas los conservan.

## Sobre la boleta

Este sistema **no emite boleta todavía**. Sigues emitiendo en el portal del
SII como hasta ahora; esto es control interno.

Pero la base ya guarda todo lo que una boleta necesita —neto, IVA
desglosado, fecha exacta, detalle de artículos— y las columnas `dte_folio`,
`dte_estado` y `dte_emitida_en` están puestas y vacías esperando. Cuando se
conecte la emisión por API, es enchufar un cliente, no rehacer la base.

## Dónde vive la base

```
%LOCALAPPDATA%\PuntoDeVenta\pos.db
```

**Fuera de OneDrive, a propósito.** OneDrive bloquea archivos mientras los
sube, puede crear "copias en conflicto" y con Archivos a Petición llega a
dejarlos a medias. Sobre una base que se está escribiendo, eso es corrupción
esperando su turno. A OneDrive van solo los respaldos, que nadie modifica.

Si alguna vez quedó una base en `datos/pos.db` (la ubicación vieja), al
arrancar se muda sola y el original queda renombrado a un lado, no se borra.

## Respaldo automático

Se respalda solo, sin que tengas que acordarte:

- **Al abrir** el sistema.
- **Cada 30 minutos** mientras está abierto.
- **Al cerrarlo** — con la ventana o con Ctrl+C. Esto último es el mejor
  esfuerzo: si se corta la luz o matas el proceso, no alcanza a correr. Lo
  que de verdad te protege es el respaldo cada 30 minutos.

Cada copia va a **tres sitios**, y basta con que uno funcione:

| Destino | De qué te salva |
|---|---|
| `D:\Respaldos\punto-de-venta` | De que muera el disco del sistema |
| `OneDrive\Respaldos\punto-de-venta` | De que muera el PC entero |
| `%LOCALAPPDATA%\PuntoDeVenta\respaldos` | De que no haya ninguno de los otros |

En la caja, abajo a la derecha, dice cuándo fue el último. Si pasa demasiado
tiempo se pone **en rojo**. El botón *Respaldar ahora* fuerza uno.

### Por qué no es un copiar y pegar

SQLite escribe en varios archivos a la vez. Copiar el `.db` mientras hay una
venta en curso puede dejarte una copia rota, y no te enteras hasta el día que
la necesitas. Aquí se usa la API de respaldo de SQLite, que produce un
archivo consistente aunque estés vendiendo en ese momento — está probado con
una transacción abierta a medias.

Y **cada copia se verifica**: se abre, se revisa su integridad y se comparan
los totales contra el original. Si algo no cuadra, la copia se descarta y
avisa.

### Cuántas se guardan

Las últimas 24, más la última de cada día de los últimos 30 días. El resto se
borra solo, así que no se llena el disco.

### Restaurar

```
respaldo.cmd
```

Opción 3. Te lista las copias, eliges una y tienes que escribir `RESTAURAR`
para confirmar. **La base actual se guarda a un lado antes de pisarla**, así
que incluso una restauración equivocada se puede deshacer.

Ten claro lo que implica: todo lo vendido después de esa copia se pierde.

Desde la terminal también:

```
python respaldo.py            respalda ahora
python respaldo.py estado     muestra qué copias hay y dónde
python respaldo.py restaurar  vuelve atrás
```

## Probar que todo sigue bien

Si tocas el código, corre esto antes de usarlo en el mostrador.

```
python prueba.py            ventas, stock, anulaciones, vuelto, IVA
python prueba-opciones.py   árbol de opciones, reglas y precios
python prueba-caja.py       turnos, informe y ciclo de pedidos
python prueba-respaldo.py   copia, verificación, rotación, restauración
python prueba-mudanza.py    traslado de la base fuera de OneDrive
python prueba-migracion.py  una base creada con una versión vieja arranca bien
                            (incluida la caja por día convertida en turnos)
python prueba-vigilante.py  el vigilante levanta, reinicia y cierra ordenado;
                            el acceso directo de "Iniciar con Windows"
python prueba-whatsapp.py   avisos: registro, envio al marcar listo, reintentos,
                            mensajes entrantes y cuidado del numero del cliente
```

**Ninguna toca tu base.** Cada una levanta su propio servidor con una base
temporal que se borra al terminar, así que puedes correrlas en pleno día de
trabajo sin miedo. Tampoco necesitan que el sistema esté corriendo.

Si alguna vez necesitas arrancar el sistema contra otra base —para probar
algo a mano, por ejemplo— usa la variable `POS_DB`:

```
set POS_DB=C:\temp\pruebas.db
python app.py
```

## Lo que falta

- Emisión de boleta electrónica
- WhatsApp por la vía oficial de Meta (cuando el negocio dependa del canal y
  no se quiera arriesgar un bloqueo): el mismo sistema, cambiando solo el
  servicio que hay detrás.
