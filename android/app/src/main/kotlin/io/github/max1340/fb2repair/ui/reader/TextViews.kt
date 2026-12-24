package io.github.max1340.fb2repair.ui.reader

import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.animate
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.BookText
import io.github.max1340.fb2repair.data.Found
import io.github.max1340.fb2repair.data.Picture
import io.github.max1340.fb2repair.data.Place
import io.github.max1340.fb2repair.ui.Motion
import io.github.max1340.fb2repair.ui.Studio
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sign

/** Где сейчас читатель. Общее для страниц и прокрутки. */
@Stable
class Position(val text: BookText, start: Place, before: Position? = null) {
    /** Начало видимого текста. При смене шрифта не меняется, поэтому место не сползает. */
    var place by mutableStateOf(start)
        private set

    /** Конец видимого текста. */
    var end: Place by mutableStateOf(before?.end ?: start)

    /** Растёт при переходе по книге: содержание, поиск, ссылка, полоса. */
    var jumps: Int by mutableIntStateOf(before?.jumps ?: 0)
        private set

    /** Откуда перешли: туда можно вернуться, пока не прочитали несколько страниц на новом месте. */
    var origin: Place? by mutableStateOf(before?.origin?.let(text::fit))
        private set
    private var steps: Int = before?.steps ?: 0

    var highlight by mutableStateOf<Found?>(null)

    val share: Float get() = text.share(end)

    /** То же место в книге, текст которой только что исправили. */
    fun on(text: BookText) = Position(text, text.fit(place), this)

    fun go(to: Place, found: Found? = null) {
        if (origin == null) origin = place
        steps = 0
        place = text.fit(to)
        highlight = found
        jumps++
    }

    fun back() {
        val to = origin ?: return
        origin = null
        highlight = null
        place = to
        jumps++
    }

    fun move(to: Place) {
        if (to == place) return
        place = to
        if (origin != null && ++steps > 3) origin = null
    }

    fun visible(at: Place) = at >= place && at < maxOf(end, Place(place.block, place.offset + 1))
}

/** Поля вокруг текста. Сравниваются по значению: иначе каждая перерисовка обрывала бы касание. */
data class Edges(val side: Dp, val top: Dp, val bottom: Dp)

// -- страницы -----------------------------------------------------------------------------

@Composable
fun PagedText(
    text: BookText, setter: Typesetter, at: Position, edges: Edges, marks: Set<String>,
    onTouch: (Touch) -> Unit, onHold: (Place) -> Unit, onMenu: () -> Unit,
    /** Получает «листать вперёд или назад»: его вызывают кнопки громкости. */
    onReady: ((forward: Boolean) -> Unit) -> Unit,
    onPage: (index: Int, count: Int) -> Unit,
) {
    val parts = remember(setter) { mutableStateMapOf<Int, List<Page>>() }
    val part = text.partOf(at.place.block)
    LaunchedEffect(setter, part) {
        for (i in listOf(part, part + 1, part - 1)) {
            if (i in text.starts.indices && i !in parts) parts[i] = withContext(Dispatchers.Default) { setter.part(i) }
        }
        parts.keys.filter { abs(it - part) > 2 }.forEach(parts::remove)
    }

    val pages = parts[part]
    val index = pages?.indexOfLast { it.start <= at.place }?.coerceAtLeast(0) ?: 0
    // Пока новая раскладка считается, на экране остаётся прежняя страница, а не пустое место.
    var last by remember { mutableStateOf<Page?>(null) }
    val current = pages?.get(index) ?: last
    // Шрифт или текст изменился: прежняя страница тает поверх новой.
    val laid = remember { arrayOfNulls<Typesetter>(1) }
    val ghost = remember(setter, pages == null) { last.takeIf { pages != null && laid[0] !== setter } }
    val melt = remember(ghost) { Animatable(1f) }
    LaunchedEffect(ghost) { if (ghost != null) melt.animateTo(0f, Motion.slow()) }
    /** Соседняя страница. Считается от текущего места, а не от нарисованного: при быстром листании они расходятся. */
    fun near(step: Int): Page? {
        val here = text.partOf(at.place.block)
        val own = parts[here] ?: return null
        val i = own.indexOfLast { it.start <= at.place }.coerceAtLeast(0)
        return own.getOrNull(i + step) ?: parts[here + step]?.let { if (step > 0) it.first() else it.last() }
    }
    SideEffect {
        last = current
        if (pages != null) laid[0] = setter
    }
    LaunchedEffect(pages, index) {
        if (pages != null) {
            at.end = pages[index].end
            onPage(index + 1, pages.size)
        }
    }

    val scope = rememberCoroutineScope()
    val density = LocalDensity.current
    var width by remember { mutableIntStateOf(0) }
    var shift by remember { mutableFloatStateOf(0f) }
    var goal by remember { mutableIntStateOf(0) }
    var turning by remember { mutableStateOf<Job?>(null) }
    /** Сколько страниц просили перелистнуть, пока следующая глава раскладывалась. */
    var waiting by remember { mutableIntStateOf(0) }
    val fade = remember { Animatable(1f) }
    LaunchedEffect(at.jumps) {
        if (at.jumps > 0) {
            fade.snapTo(0f)
            fade.animateTo(1f, Motion.slow())
        }
    }

    // Лямбда, а не ссылка: ссылки на локальную функцию равны, даже если страницы внутри уже другие.
    val now by rememberUpdatedState { step: Int -> near(step) }
    /** Завершает начатое листание сразу: быстрые нажатия не теряются. */
    fun settle() {
        turning?.cancel()
        turning = null
        now(goal).takeIf { goal != 0 }?.let {
            at.move(it.start)
            at.highlight = null
        }
        goal = 0
        waiting = 0
        shift = 0f
    }

    fun slide(step: Int, velocity: Float = 0f) {
        goal = step
        turning = scope.launch {
            animate(shift, -step * width.toFloat(), velocity, Motion.slow()) { value, _ -> shift = value }
            settle()
        }
    }

    fun turn(step: Int) {
        if (waiting != 0) {
            waiting += step
            return
        }
        settle()
        if (now(step) != null) return slide(step)
        // Следующая глава ещё раскладывается по страницам: это несколько кадров. У края книги ждать нечего.
        if (text.partOf(at.place.block) + step !in text.starts.indices) return
        waiting = step
        turning = scope.launch {
            repeat(60) {
                withFrameNanos { }
                val way = waiting.sign
                val next = now(way)
                when {
                    way == 0 -> return@launch
                    next != null && waiting == way -> {
                        waiting = 0
                        return@launch slide(way)
                    }
                    next != null -> {
                        at.move(next.start)
                        waiting -= way
                    }
                }
            }
            waiting = 0
        }
    }

    val turnNow by rememberUpdatedState { step: Int -> turn(step) }
    DisposableEffect(Unit) {
        onReady { forward -> turnNow(if (forward) 1 else -1) }
        onDispose { }
    }

    val touch by rememberUpdatedState(onTouch)
    val menu by rememberUpdatedState(onMenu)
    val hold by rememberUpdatedState(onHold)
    val shown by rememberUpdatedState(current)
    val marked by rememberUpdatedState(marks)
    val forward = stringResource(R.string.read_next_page)
    val backward = stringResource(R.string.read_previous_page)
    val menuLabel = stringResource(R.string.read_menu)
    Box(
        Modifier.fillMaxSize()
            .graphicsLayer { alpha = fade.value }
            .semantics {
                contentDescription = shown?.let { plain(text, it) }.orEmpty()
                onClick(menuLabel) { menu(); true }
                customActions = listOf(
                    CustomAccessibilityAction(forward) { turnNow(1); true },
                    CustomAccessibilityAction(backward) { turnNow(-1); true },
                )
            }
            .draggable(
                rememberDraggableState { delta ->
                    val next = shift + delta
                    // За краем книги страница поддаётся, но не уходит.
                    shift += if (now(if (next < 0) 1 else -1) == null) delta * 0.25f else delta
                },
                Orientation.Horizontal,
                onDragStarted = { settle() },
                onDragStopped = { velocity ->
                    val step = when {
                        velocity < -with(density) { 300.dp.toPx() } && shift < 0 -> 1
                        velocity > with(density) { 300.dp.toPx() } && shift > 0 -> -1
                        shift < -width * 0.3f -> 1
                        shift > width * 0.3f -> -1
                        else -> 0
                    }
                    slide(if (step != 0 && now(step) == null) 0 else step, velocity)
                },
            )
            .pointerInput(edges, text) {
                detectTapGestures(onLongPress = { press ->
                    val y = press.y - edges.top.toPx()
                    val s = shown?.slices?.firstOrNull { y >= it.y && y < it.y + it.height } ?: return@detectTapGestures
                    val block = s.piece as SetBlock
                    if (block.picture != null) touch(Touch.Image(block.picture)) else block.placeAt(y - s.y + block.top(s.from))?.let(hold)
                }) { tap ->
                    val page = shown
                    val x = tap.x - edges.side.toPx()
                    val y = tap.y - edges.top.toPx()
                    val reach = 14.dp.toPx()
                    val hit = page?.slices?.filter { y > it.y - reach && y < it.y + it.height + reach }?.firstNotNullOfOrNull { s ->
                        (s.piece as SetBlock).touch(text.blocks[s.piece.block], x, y - s.y + s.piece.top(s.from), reach, marked)
                    }
                    when {
                        hit is Touch.Link || hit is Touch.Edit -> touch(hit)
                        tap.x < size.width * 0.28f -> turnNow(-1)
                        tap.x > size.width * 0.72f -> turnNow(1)
                        // Картинка во всю страницу не должна мешать ни листать, ни открывать меню.
                        hit != null && page?.slices?.any { (it.piece as SetBlock).fills(size.height) } != true -> touch(hit)
                        else -> menu()
                    }
                }
            },
    ) {
        Canvas(Modifier.fillMaxSize()) { width = size.width.roundToInt() }
        listOf(-1 to near(-1), 0 to current, 1 to near(1)).forEach { (step, page) ->
            key(page ?: step) {
                if (page != null)
                PageView(
                    page, at.highlight.takeIf { step == 0 }, marks,
                    Modifier.graphicsLayer { translationX = shift + step * size.width }
                        .padding(start = edges.side, top = edges.top, end = edges.side, bottom = edges.bottom),
                )
            }
        }
        if (ghost != null && melt.value > 0f && shift == 0f) PageView(
            ghost, null, emptySet(),
            Modifier.graphicsLayer { alpha = melt.value }.background(Studio.colors.app)
                .padding(start = edges.side, top = edges.top, end = edges.side, bottom = edges.bottom),
        )
    }
}

/** Место в тексте на высоте [y] от верха блока; null — текста в блоке нет. */
private fun SetBlock.placeAt(y: Float): Place? {
    val layout = layout ?: return null
    return Place(block, layout.getLineStart(layout.getLineForVertical(y.toInt().coerceAtLeast(0))))
}

private fun plain(text: BookText, page: Page) = page.slices.joinToString("\n") { s ->
    text.blocks[s.piece.block].text.let { it.substring(s.piece.start(s.from).coerceAtMost(it.length), s.piece.start(s.to).coerceAtMost(it.length)) }
}

@Composable
private fun PageView(page: Page, found: Found?, marks: Set<String>, modifier: Modifier) {
    val c = Studio.colors
    Box(modifier.fillMaxSize()) {
        Canvas(Modifier.fillMaxSize()) {
            page.slices.forEach { slice(it.piece as SetBlock, it.from, it.to, it.y, c.ink, c.line, found, marks) }
        }
        page.slices.forEach { s ->
            val b = s.piece as SetBlock
            b.picture?.let { BookImage(it, b.width, b.height, Modifier.offset { IntOffset(b.left, s.y) }) }
        }
    }
}

private fun DrawScope.slice(b: SetBlock, from: Int, to: Int, y: Int, ink: Color, line: Color, found: Found?, marks: Set<String>) {
    translate(b.left.toFloat(), (y - b.top(from)).toFloat()) {
        if (b.rule) drawRect(line, Offset.Zero, Size(b.width.toFloat(), b.height.toFloat()))
        val layout = b.layout ?: return@translate
        if (found != null && found.place.block == b.block) {
            b.boxes(found.place.offset, found.place.offset + found.length)
                .filter { it.top >= b.top(from) && it.bottom <= b.top(to) }
                .forEach { drawRect(ink.copy(alpha = 0.16f), Offset(it.left, it.top), Size(it.right - it.left, it.bottom - it.top)) }
        }
        // Точки, а не сплошная черта: ей в книге подчёркнуты ссылки.
        val dot = 2.dp.toPx()
        for (spot in b.spots) if (spot.edit in marks) for (range in spot.ranges) {
            for (s in b.boxes(range.first, range.last + 1)) if (s.top >= b.top(from) && s.bottom <= b.top(to)) {
                val y0 = s.base + (s.bottom - s.base) * 0.55f
                drawLine(
                    ink.copy(alpha = 0.6f), Offset(s.left + dot / 2, y0), Offset(s.right, y0), dot, StrokeCap.Round,
                    PathEffect.dashPathEffect(floatArrayOf(0.01f, dot * 2)),
                )
            }
        }
        clipRect(-size.width, b.top(from).toFloat(), size.width * 2, b.top(to).toFloat()) {
            drawIntoCanvas { canvas ->
                layout.paint.color = ink.toArgb()
                layout.draw(canvas.nativeCanvas)
            }
        }
    }
}

// -- прокрутка ----------------------------------------------------------------------------

@Composable
fun ScrolledText(
    text: BookText, setter: Typesetter, at: Position, edges: Edges, marks: Set<String>,
    onTouch: (Touch) -> Unit, onHold: (Place) -> Unit, onMenu: () -> Unit, onReady: ((forward: Boolean) -> Unit) -> Unit,
) {
    val list = rememberLazyListState(at.place.block)
    val scope = rememberCoroutineScope()
    // После правки абзаца список остаётся на своём месте сам.
    LaunchedEffect(setter.sheet, at.jumps) {
        val block = setter.block(at.place.block)
        val line = block.layout?.getLineForOffset(at.place.offset) ?: 0
        val top = if (line == 0) 0 else block.before + block.top(line)
        // Найденное и спорное место ставим ближе к середине: вокруг него нужен соседний текст.
        list.scrollToItem(at.place.block, if (at.highlight == null) top else top - list.layoutInfo.viewportSize.height / 3)
    }
    LaunchedEffect(setter) {
        snapshotFlow { Triple(list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset, list.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0) }
            .collectLatest { (first, offset, last) ->
                at.end = if (!list.canScrollForward && last > 0) Place(text.blocks.size) else Place(last)
                if (list.isScrollInProgress) at.highlight = null
                delay(120)
                // Место, с которого список только что показан, не трогаем: иначе оно сползало бы к началу строки.
                val block = setter.block(first)
                val line = block.layout?.getLineForVertical((offset - block.before).coerceAtLeast(0)) ?: 0
                val seen = Place(first, block.start(line).coerceAtMost(text.blocks[first].text.length))
                val next = if (line + 1 < block.lines) Place(first, block.start(line + 1)) else Place(first + 1)
                if (at.place < seen || at.place >= next) at.move(seen)
            }
    }
    DisposableEffect(Unit) {
        onReady { forward ->
            scope.launch { list.animateScrollBy(list.layoutInfo.viewportSize.height * (if (forward) 0.85f else -0.85f), Motion.slow()) }
        }
        onDispose { }
    }
    val touch by rememberUpdatedState(onTouch)
    val hold by rememberUpdatedState(onHold)
    val menu by rememberUpdatedState(onMenu)
    val marked by rememberUpdatedState(marks)
    val blocks = remember(setter) { mutableStateMapOf<Int, SetBlock>() }
    val c = Studio.colors
    LazyColumn(
        Modifier.fillMaxSize().pointerInput(edges, setter) {
            detectTapGestures(onLongPress = { press ->
                val y = press.y + list.layoutInfo.viewportStartOffset
                val item = list.layoutInfo.visibleItemsInfo.firstOrNull { y >= it.offset && y < it.offset + it.size }
                val block = item?.let { blocks[it.index] } ?: return@detectTapGestures
                if (block.picture != null) touch(Touch.Image(block.picture)) else block.placeAt(y - item.offset - block.before)?.let(hold)
            }) { tap ->
                val y = tap.y + list.layoutInfo.viewportStartOffset
                val item = list.layoutInfo.visibleItemsInfo.firstOrNull { y >= it.offset && y < it.offset + it.size }
                val block = item?.let { blocks[it.index] }
                val hit = block?.touch(text.blocks[item.index], tap.x - edges.side.toPx(), y - item.offset - block.before, 14.dp.toPx(), marked)
                if (hit != null && !block.fills(size.height)) touch(hit) else menu()
            }
        },
        list, contentPadding = PaddingValues(start = edges.side, top = edges.top, end = edges.side, bottom = edges.bottom),
    ) {
        items(text.blocks.size, key = { it }) { i ->
            val b = remember(setter) { setter.block(i) }
            DisposableEffect(b) {
                blocks[i] = b
                onDispose { if (blocks[i] === b) blocks.remove(i) }
            }
            BlockView(b, text, at.highlight, c.ink, c.line, marks)
        }
    }
}

/** Один блок со своими отступами: в прокрутке и на панели сноски. */
@Composable
fun BlockView(b: SetBlock, text: BookText, found: Found?, ink: Color, line: Color, marks: Set<String> = emptySet()) {
    val density = LocalDensity.current
    val body = if (b.blank) 0 else b.top(b.lines)
    Box(
        Modifier.fillMaxWidth().height(with(density) { (b.before + body + b.after).toDp() })
            .semantics { contentDescription = text.blocks[b.block].text },
    ) {
        if (b.blank) return@Box
        Canvas(Modifier.fillMaxSize()) { slice(b, 0, b.lines, b.before, ink, line, found, marks) }
        b.picture?.let { BookImage(it, b.width, b.height, Modifier.offset { IntOffset(b.left, b.before) }) }
    }
}

// -- картинки -----------------------------------------------------------------------------

private val pictures = object : LruCache<String, ImageBitmap>(48 * 1024 * 1024) {
    override fun sizeOf(key: String, value: ImageBitmap) = value.width * value.height * 4
}

/** Картинка книги, уменьшенная до [width] точек по ширине. */
@Composable
fun rememberPicture(picture: Picture, width: Int): ImageBitmap? {
    val key = "${picture.file}:$width"
    return produceState(pictures[key], key) {
        if (value == null) value = withContext(Dispatchers.IO) {
            var sample = 1
            while (picture.width / (sample * 2) >= width) sample *= 2
            runCatching {
                BitmapFactory.decodeFile(picture.file, BitmapFactory.Options().apply { inSampleSize = sample })?.asImageBitmap()
            }.getOrNull()?.also { pictures.put(key, it) }
        }
    }.value
}

@Composable
private fun BookImage(picture: Picture, width: Int, height: Int, modifier: Modifier) {
    val density = LocalDensity.current
    val image = rememberPicture(picture, width)
    val label = stringResource(R.string.read_picture)
    Box(modifier.size(with(density) { width.toDp() }, with(density) { height.toDp() }).semantics { contentDescription = label }) {
        // Чёрный рисунок на прозрачном фоне в тёмной теме был бы не виден.
        if (image != null) Image(
            image, contentDescription = null, contentScale = ContentScale.FillBounds,
            modifier = Modifier.fillMaxSize().then(if (image.hasAlpha) Modifier.background(Color.White) else Modifier),
        )
    }
}
