package io.github.max1340.fb2repair.ui.reader

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.horizontalDrag
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.setProgress
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.BookText
import io.github.max1340.fb2repair.data.Bookmark
import io.github.max1340.fb2repair.data.Found
import io.github.max1340.fb2repair.data.Heading
import io.github.max1340.fb2repair.data.Look
import io.github.max1340.fb2repair.data.Picture
import io.github.max1340.fb2repair.data.Place
import io.github.max1340.fb2repair.data.Spot
import io.github.max1340.fb2repair.data.ThemeChoice
import io.github.max1340.fb2repair.ui.BackHeader
import io.github.max1340.fb2repair.ui.Divider
import io.github.max1340.fb2repair.ui.IconAction
import io.github.max1340.fb2repair.ui.Icons
import io.github.max1340.fb2repair.ui.Motion
import io.github.max1340.fb2repair.ui.SearchField
import io.github.max1340.fb2repair.ui.Studio
import io.github.max1340.fb2repair.ui.StudioSheet
import io.github.max1340.fb2repair.ui.Tabs
import io.github.max1340.fb2repair.ui.ToggleRow
import io.github.max1340.fb2repair.ui.Type
import io.github.max1340.fb2repair.ui.pressable
import io.github.max1340.fb2repair.ui.themeName
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// -- переход по книге ---------------------------------------------------------------------

/** Полоса, по которой переходят в любое место книги. Пока ведут палец, видно, куда попадут. */
@Composable
fun JumpBar(text: BookText, at: Position, modifier: Modifier) {
    val c = Studio.colors
    var preview by remember { mutableStateOf<Float?>(null) }
    val share = preview ?: at.share
    val place = preview?.let { text.placeAt(it) }
    val chapter = text.headingAt(place?.block ?: at.place.block)?.title.orEmpty()
    val go by rememberUpdatedState { to: Float -> at.go(text.placeAt(to)) }
    val label = stringResource(R.string.read_position)
    Column(modifier) {
        Row(Modifier.fillMaxWidth().heightIn(min = 44.dp), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
            if (at.origin != null && preview == null) Box(Modifier.weight(1f)) { ReturnAction(at) }
            else Text(chapter, Modifier.weight(1f), style = Type.small, color = c.ink2, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(stringResource(R.string.percent, (share * 100).toInt()), style = Type.small, color = c.ink2)
        }
        Canvas(
            Modifier.fillMaxWidth().height(36.dp)
                .semantics {
                    contentDescription = label
                    progressBarRangeInfo = ProgressBarRangeInfo(share, 0f..1f)
                    setProgress { go(it); true }
                }
                .pointerInput(Unit) {
                    val edge = 9.dp.toPx()
                    awaitEachGesture {
                        val down = awaitFirstDown()
                        down.consume()
                        fun value(x: Float) = ((x - edge) / (size.width - edge * 2)).coerceIn(0f, 1f)
                        preview = value(down.position.x)
                        val done = horizontalDrag(down.id) {
                            it.consume()
                            preview = value(it.position.x)
                        }
                        if (done) preview?.let { go(it) }
                        preview = null
                    }
                },
        ) {
            val r = 9.dp.toPx()
            val x = r + (size.width - r * 2) * share
            val h = 3.dp.toPx()
            drawRect(c.line, Offset(0f, center.y - h / 2), Size(size.width, h))
            drawRect(c.ink, Offset(0f, center.y - h / 2), Size(x, h))
            drawCircle(c.ink, r, Offset(x, center.y))
        }
    }
}

// -- содержание и закладки ----------------------------------------------------------------

@Composable
fun ContentsPage(
    text: BookText, current: Heading?, bookmarks: List<Bookmark>,
    /** Спорные места, которые ещё предстоит решить. */
    spots: List<Spot>, onNext: () -> Unit,
    onBack: () -> Unit, onGo: (Place) -> Unit, onRemove: (Bookmark) -> Unit,
) {
    var tab by rememberSaveable { mutableStateOf("contents") }
    val c = Studio.colors
    Column(Modifier.fillMaxSize().background(c.app).statusBarsPadding()) {
        BackHeader(stringResource(R.string.read_contents), onBack)
        Tabs(
            listOf("contents" to stringResource(R.string.read_chapters), "marks" to stringResource(R.string.read_bookmarks)),
            tab, { tab = it }, Modifier.padding(horizontal = 20.dp),
        )
        val padding = PaddingValues(start = 20.dp, end = 20.dp, bottom = 40.dp)
        if (tab == "contents") {
            val disputed = remember(text, spots) { spots.groupingBy { text.headingAt(it.block) }.eachCount() }
            if (spots.isNotEmpty()) Column(Modifier.padding(horizontal = 20.dp)) {
                NextEdit(spots.size, onNext = onNext)
                Divider()
            }
            val list = rememberLazyListState((text.contents.indexOf(current) - 3).coerceAtLeast(0))
            LazyColumn(Modifier.fillMaxSize(), list, padding) {
                if (text.contents.isEmpty()) item { Hint(R.string.read_no_contents) }
                itemsIndexed(text.contents) { i, heading ->
                    if (i > 0) Divider()
                    val on = heading === current
                    Row(
                        Modifier.fillMaxWidth().semantics { selected = on }.pressable { onGo(Place(heading.block)) }.heightIn(min = 52.dp)
                            .padding(start = 16.dp * heading.level.coerceAtMost(4), top = 10.dp, bottom = 10.dp),
                        Arrangement.spacedBy(16.dp), Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f), Arrangement.spacedBy(3.dp)) {
                            Text(
                                heading.title.ifEmpty { stringResource(R.string.read_notes) },
                                fontWeight = if (on) FontWeight.Bold else FontWeight.Normal,
                            )
                            disputed[heading]?.let {
                                Text(pluralStringResource(R.plurals.disputed, it, it), style = Type.small, color = c.ink2)
                            }
                        }
                        Text(stringResource(R.string.percent, (text.share(Place(heading.block)) * 100).toInt()), style = Type.small, color = c.ink3)
                    }
                }
            }
        } else LazyColumn(Modifier.fillMaxSize(), contentPadding = padding) {
            if (bookmarks.isEmpty()) item { Hint(R.string.read_no_bookmarks) }
            items(bookmarks, key = { "${it.place.block}:${it.place.offset}" }) { mark ->
                Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f).pressable { onGo(mark.place) }.padding(vertical = 12.dp), Arrangement.spacedBy(3.dp)) {
                            Text(mark.text.ifEmpty { stringResource(R.string.read_picture) }, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Text(
                                listOf(mark.chapter, stringResource(R.string.percent, (mark.share * 100).toInt())).filter { it.isNotEmpty() }.joinToString(", "),
                                style = Type.small, color = c.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                        }
                        IconAction(Icons.Close, stringResource(R.string.read_unmark), { onRemove(mark) })
                    }
                    Divider()
                }
            }
        }
    }
}

@Composable
private fun Hint(text: Int) = Text(stringResource(text), Modifier.padding(top = 28.dp), color = Studio.colors.ink2)

// -- поиск --------------------------------------------------------------------------------

@Composable
fun SearchPage(text: BookText, query: String, onQuery: (String) -> Unit, onBack: () -> Unit, onGo: (Found) -> Unit) {
    val c = Studio.colors
    val found by produceState<List<Found>?>(null, text, query) {
        value = if (query.trim().length < 2) null else {
            delay(200)
            withContext(Dispatchers.Default) { text.search(query) }
        }
    }
    Column(Modifier.fillMaxSize().background(c.app).statusBarsPadding().imePadding()) {
        SearchField(query, onQuery, onBack, R.string.read_search_hint)
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, end = 20.dp, bottom = 40.dp)) {
            val rows = found ?: return@LazyColumn
            if (rows.isEmpty()) item { Hint(R.string.empty_search) }
            items(rows) { hit ->
                Column(Modifier.fillMaxWidth().pressable { onGo(hit) }.padding(vertical = 12.dp), Arrangement.spacedBy(3.dp)) {
                    Text(buildAnnotatedString {
                        append(hit.before)
                        withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(hit.match) }
                        append(hit.after)
                    })
                    Text(
                        listOf(text.headingAt(hit.place.block)?.title.orEmpty(), stringResource(R.string.percent, (text.share(hit.place) * 100).toInt()))
                            .filter { it.isNotEmpty() }.joinToString(", "),
                        style = Type.small, color = c.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    )
                }
                Divider()
            }
        }
    }
}

// -- вид текста ---------------------------------------------------------------------------

/** Книга за панелью не затемняется: каждое изменение сразу видно в тексте. */
@Composable
fun LookSheet(look: Look, theme: ThemeChoice, editable: Boolean, onLook: (Look) -> Unit, onTheme: (ThemeChoice) -> Unit, onDismiss: () -> Unit) =
    StudioSheet(onDismiss, scrim = Color.Transparent) {
        val half = with(LocalDensity.current) { (LocalWindowInfo.current.containerSize.height * 0.52f).toDp() }
        Column(Modifier.heightIn(max = half).verticalScroll(rememberScrollState()), Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(stringResource(R.string.read_size), Modifier.weight(1f), style = Type.item)
                IconAction(Icons.Minus, stringResource(R.string.read_smaller), { onLook(look.copy(size = look.size - 1)) }, enabled = look.size > Look.SIZES.first)
                Text(look.size.toString(), Modifier.widthIn(min = 32.dp), textAlign = TextAlign.Center)
                IconAction(Icons.Plus, stringResource(R.string.read_larger), { onLook(look.copy(size = look.size + 1)) }, enabled = look.size < Look.SIZES.last)
            }
            Options(R.string.read_font, listOf(true to R.string.read_serif, false to R.string.read_sans), look.serif) { onLook(look.copy(serif = it)) }
            Options(R.string.read_spacing, listOf(0 to R.string.read_tight, 1 to R.string.read_normal, 2 to R.string.read_loose), look.spacing) {
                onLook(look.copy(spacing = it))
            }
            Options(R.string.read_margins, listOf(0 to R.string.read_narrow, 1 to R.string.read_medium, 2 to R.string.read_wide), look.margins) {
                onLook(look.copy(margins = it))
            }
            Options(R.string.read_mode, listOf(false to R.string.read_pages, true to R.string.read_scroll), look.scroll) { onLook(look.copy(scroll = it)) }
            Text(stringResource(R.string.theme), Modifier.padding(top = 8.dp), style = Type.group, color = Studio.colors.ink2)
            Tabs(ThemeChoice.entries.map { it to themeName(it) }, theme, onTheme)
            if (editable) ToggleRow(R.string.read_clean, R.string.read_clean_text, look.clean) { onLook(look.copy(clean = it)) }
            ToggleRow(R.string.read_justify, R.string.read_justify_text, look.justify) { onLook(look.copy(justify = it)) }
            ToggleRow(R.string.read_hyphens, R.string.read_hyphens_text, look.hyphens) { onLook(look.copy(hyphens = it)) }
            ToggleRow(R.string.read_volume, R.string.read_volume_text, look.volumeKeys) { onLook(look.copy(volumeKeys = it)) }
        }
    }

@Composable
private fun <T> Options(title: Int, items: List<Pair<T, Int>>, selected: T, onSelect: (T) -> Unit) {
    Text(stringResource(title), Modifier.padding(top = 8.dp), style = Type.group, color = Studio.colors.ink2)
    Tabs(items.map { (value, name) -> value to stringResource(name) }, selected, onSelect)
}

// -- сноска и картинка --------------------------------------------------------------------

@Composable
fun NoteSheet(text: BookText, range: IntRange, look: Look, onDismiss: () -> Unit) = StudioSheet(onDismiss) {
    val c = Studio.colors
    val density = LocalDensity.current
    val resources = LocalContext.current.resources
    val half = with(density) { (LocalWindowInfo.current.containerSize.height * 0.6f).toDp() }
    // Номер сноски над её текстом повторял бы то, на что только что нажали.
    val head = range.takeWhile { text.blocks[it].kind == "sub" || text.blocks[it].kind == "h" }
    val body = if (head.size < range.count()) range.drop(head.size) else range.toList()
    Text(stringResource(R.string.read_note), style = Type.heading)
    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val sheet = with(density) { Sheet(look, maxWidth.roundToPx(), half.roundToPx(), density.density, fontScale) }
        val setter = remember(text, sheet) { Typesetter(text, sheet, resources) }
        Column(Modifier.heightIn(max = half).verticalScroll(rememberScrollState()).padding(bottom = 12.dp)) {
            body.forEach { i -> BlockView(remember(setter, i) { setter.block(i) }, text, null, c.ink, c.line) }
        }
    }
}

/** Картинка на весь экран: два касания или два пальца увеличивают, одно касание закрывает. */
@Composable
fun PictureView(picture: Picture?, onClose: () -> Unit) {
    var last by remember { mutableStateOf(picture) }
    if (picture != null) last = picture
    AnimatedVisibility(picture != null, enter = fadeIn(Motion.base()), exit = fadeOut(Motion.base())) {
        val shown = last ?: return@AnimatedVisibility
        val scope = rememberCoroutineScope()
        val zoom = remember { Animatable(1f) }
        var x by remember { mutableFloatStateOf(0f) }
        var y by remember { mutableFloatStateOf(0f) }
        val close by rememberUpdatedState(onClose)
        val label = stringResource(R.string.read_picture)
        BoxWithConstraints(
            Modifier.fillMaxSize().background(Studio.colors.app).semantics { contentDescription = label }
                .pointerInput(Unit) {
                    detectTapGestures(
                        onDoubleTap = {
                            scope.launch {
                                val near = zoom.value > 1.2f
                                if (near) { x = 0f; y = 0f }
                                zoom.animateTo(if (near) 1f else 2.5f, Motion.slow())
                            }
                        },
                        onTap = { close() },
                    )
                }
                .pointerInput(Unit) {
                    detectTransformGestures { _, pan, scale, _ ->
                        val next = (zoom.value * scale).coerceIn(1f, 6f)
                        scope.launch { zoom.snapTo(next) }
                        val reachX = size.width * (next - 1) / 2
                        val reachY = size.height * (next - 1) / 2
                        x = (x + pan.x).coerceIn(-reachX, reachX)
                        y = (y + pan.y).coerceIn(-reachY, reachY)
                    }
                },
        ) {
            val image = rememberPicture(shown, (constraints.maxWidth * 2).coerceAtMost(shown.width))
            if (image != null) Image(
                image, contentDescription = null, contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize().graphicsLayer { scaleX = zoom.value; scaleY = zoom.value; translationX = x; translationY = y },
            )
        }
    }
    BackHandler(picture != null, onClose)
}
