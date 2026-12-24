package io.github.max1340.fb2repair.ui.reader

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.BoxWithConstraintsScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.windowInsetsTopHeight
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalResources
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.net.toUri
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.BookText
import io.github.max1340.fb2repair.data.Bookmark
import io.github.max1340.fb2repair.data.Decision
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.Found
import io.github.max1340.fb2repair.data.Look
import io.github.max1340.fb2repair.data.Picture
import io.github.max1340.fb2repair.data.Place
import io.github.max1340.fb2repair.data.ReaderState
import io.github.max1340.fb2repair.data.Reading
import io.github.max1340.fb2repair.data.ThemeChoice
import io.github.max1340.fb2repair.ui.BackHeader
import io.github.max1340.fb2repair.ui.Divider
import io.github.max1340.fb2repair.ui.EditSheet
import io.github.max1340.fb2repair.ui.IconAction
import io.github.max1340.fb2repair.ui.Icons
import io.github.max1340.fb2repair.ui.Message
import io.github.max1340.fb2repair.ui.Motion
import io.github.max1340.fb2repair.ui.Studio
import io.github.max1340.fb2repair.ui.TextAction
import io.github.max1340.fb2repair.ui.Type
import io.github.max1340.fb2repair.ui.pressable
import kotlinx.coroutines.delay

class ReaderActions(
    val close: () -> Unit,
    val retry: () -> Unit,
    /** Читатель дошёл до [Place]; вторым — доля прочитанного. */
    val moved: (Place, Float) -> Unit,
    val bookmarks: (List<Bookmark>) -> Unit,
    val look: (Look) -> Unit,
    val theme: (ThemeChoice) -> Unit,
    /** Кому отдать кнопки громкости; null — вернуть их системе. */
    val volumeKeys: (((forward: Boolean) -> Unit)?) -> Unit,
    val decide: (List<String>, Decision) -> Unit,
    /** Исправить абзац, где стоит правка. */
    val rewrite: (edit: String) -> Unit,
    /** Исправить абзац под этим номером. */
    val correct: (paragraph: Int) -> Unit,
    /** Читатель уже знает, как исправить абзац. */
    val tipSeen: () -> Unit,
)

@Composable
fun ReaderScreen(
    title: String, state: ReaderState, reading: Reading, edits: List<Edit>, look: Look, theme: ThemeChoice, tip: Boolean, on: ReaderActions,
) {
    // Текст освобождают, как только читатель вышел, а экран ещё гаснет.
    var last by remember { mutableStateOf(state) }
    if (state.book.isNotEmpty()) last = state
    Box(Modifier.fillMaxSize().background(Studio.colors.app)) {
        AnimatedContent(
            last, transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) }, label = "reader",
            contentKey = { Triple(it.book, it.error, it.text != null) },
        ) { shown ->
            when {
                shown.text != null -> Reader(title, shown.text, reading, edits, look, theme, tip, on)
                shown.error != null -> Column(Modifier.fillMaxSize().statusBarsPadding()) {
                    BackHeader(title, on.close)
                    Message(
                        stringResource(R.string.read_failed), shown.error.ifEmpty { stringResource(R.string.action_failed) },
                        stringResource(R.string.retry), on.retry,
                    )
                }
                else -> Opening()
            }
        }
    }
}

/** Книга открывается за доли секунды, поэтому надпись появляется, только если это затянулось. */
@Composable
private fun Opening() {
    var slow by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { delay(400); slow = true }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        AnimatedVisibility(slow, enter = fadeIn(Motion.slow())) {
            Text(stringResource(R.string.read_opening), color = Studio.colors.ink3)
        }
    }
}

private val SIDES = listOf(16.dp, 24.dp, 38.dp)
private const val AWAKE_MS = 10 * 60_000L

@Composable
private fun Reader(
    title: String, text: BookText, reading: Reading, edits: List<Edit>, look: Look, theme: ThemeChoice, tip: Boolean, on: ReaderActions,
) {
    val known = remember { arrayOfNulls<Position>(1) }
    val at = remember(text) { (known[0]?.on(text) ?: Position(text, text.fit(reading.place))).also { known[0] = it } }
    var menu by rememberSaveable { mutableStateOf(false) }
    /** Открытая поверх книги страница: contents, search или пусто. */
    var over by rememberSaveable { mutableStateOf("") }
    var viewing by rememberSaveable { mutableStateOf(false) }
    var note by remember { mutableStateOf<IntRange?>(null) }
    var picture by remember { mutableStateOf<Picture?>(null) }
    var query by rememberSaveable { mutableStateOf("") }
    var turn by remember { mutableStateOf<((Boolean) -> Unit)?>(null) }
    var page by remember { mutableStateOf(0 to 0) }

    val byId = remember(edits) { edits.associateBy { it.id } }
    /** Спорные места. Решённое исчезает сразу, не дожидаясь нового текста. */
    val disputed = remember(text, byId) { text.spots.filter { it.ranges.isNotEmpty() && byId[it.edit]?.disputed != false } }
    val spots = if (look.clean) emptyList() else disputed
    val marks = remember(spots) { spots.mapTo(HashSet()) { it.edit } }
    /** Правка, которую открыли, и абзац, на котором задержали палец. */
    var asked by remember { mutableStateOf("") }
    var held by remember { mutableStateOf<Place?>(null) }
    /** Только что решили правку: внизу страницы можно перейти к следующей. */
    var decided by remember { mutableStateOf(false) }
    val next = {
        text.next(spots, at.highlight?.place?.let { it.copy(offset = it.offset + 1) } ?: at.place)?.let {
            decided = false
            at.go(it.place, Found(it.place, it.ranges.last().last + 1 - it.place.offset))
        }
        Unit
    }
    val view = LocalView.current
    val context = LocalContext.current

    // Заглянуть в примечания в конце не значит дочитать книгу.
    LaunchedEffect(at.place, at.end) { on.moved(at.place, if (at.place.block < text.main) at.share else reading.share) }

    // Экран не гаснет, пока книгу читают, но и не горит всю ночь, если уснули.
    LaunchedEffect(at.place) {
        view.keepScreenOn = true
        delay(AWAKE_MS)
        view.keepScreenOn = false
    }
    val busy = menu || over.isNotEmpty() || viewing || note != null || picture != null || asked.isNotEmpty() || held != null
    LaunchedEffect(at.place) { decided = false }
    val window = (context as Activity).window
    val bars = remember(window) {
        WindowCompat.getInsetsController(window, view).apply {
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }
    LaunchedEffect(busy) {
        if (busy) bars.show(WindowInsetsCompat.Type.systemBars()) else bars.hide(WindowInsetsCompat.Type.systemBars())
    }
    DisposableEffect(Unit) {
        onDispose {
            view.keepScreenOn = false
            bars.show(WindowInsetsCompat.Type.systemBars())
        }
    }
    DisposableEffect(turn, busy, look.volumeKeys) {
        on.volumeKeys(turn.takeIf { !busy && look.volumeKeys })
        onDispose { on.volumeKeys(null) }
    }

    val marked = reading.bookmarks.filter { at.visible(it.place) }
    val chapter = text.headingAt(maxOf(at.place.block, at.end.block - 1).coerceAtMost(text.blocks.size - 1))
    val chapterTitle = chapter?.title?.ifEmpty { stringResource(R.string.read_notes) }.orEmpty()

    // Лямбды, а не функции: ссылки на локальную функцию равны, даже если внутри уже другое место книги.
    val onTouch: (Touch) -> Unit = { touch ->
        when (touch) {
            is Touch.Image -> picture = touch.picture
            is Touch.Edit -> asked = touch.id
            is Touch.Link -> when (touch.mark.kind) {
                "n" -> note = text.notes[touch.mark.value]
                "a" -> text.targets[touch.mark.value]?.let { at.go(Place(it)) }
                else -> try {
                    context.startActivity(Intent(Intent.ACTION_VIEW, touch.mark.value.toUri()))
                } catch (_: ActivityNotFoundException) {  // открыть ссылку на этом телефоне нечем
                }
            }
        }
    }

    val haptic = LocalHapticFeedback.current
    val onHold: (Place) -> Unit = { place ->
        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
        at.highlight = text.whole(place)
        held = place
        on.tipSeen()
    }

    // Страница под содержанием и поиском не видна, и TalkBack её тоже не читает.
    BoxWithConstraints(Modifier.fillMaxSize().then(if (over.isEmpty()) Modifier else Modifier.clearAndSetSemantics { })) {
        val edges = edges(look)
        val setter = setter(text, look, edges)
        if (look.scroll) ScrolledText(text, setter, at, edges, marks, onTouch, onHold, { menu = !menu }, { turn = it })
        else {
            PagedText(text, setter, at, edges, marks, onTouch, onHold, { menu = !menu }, { turn = it }, { index, count -> page = index to count })
            Footer(
                chapterTitle, if (text.contents.isEmpty()) null else page, at, marked.isNotEmpty(),
                if (decided && spots.isNotEmpty()) next else null,
                Modifier.align(Alignment.BottomCenter).padding(horizontal = edges.side),
            )
        }

        // Пока открыта панель, любое касание текста только закрывает её.
        if (menu) Box(Modifier.fillMaxSize().pointerInput(Unit) { detectTapGestures { menu = false } })

        // В прокрутке текст идёт до самого верха: под часами его закрываем.
        AnimatedVisibility(look.scroll && busy, enter = fadeIn(Motion.base()), exit = fadeOut(Motion.base())) {
            Box(Modifier.fillMaxWidth().windowInsetsTopHeight(WindowInsets.statusBars).background(Studio.colors.app))
        }

        AnimatedVisibility(
            menu, Modifier.align(Alignment.TopCenter),
            enter = slideInVertically(Motion.base()) { -it } + fadeIn(Motion.base()),
            exit = slideOutVertically(Motion.base()) { -it } + fadeOut(Motion.base()),
        ) {
            Column(Modifier.fillMaxWidth().background(Studio.colors.surface).pointerInput(Unit) { detectTapGestures { } }.statusBarsPadding()) {
                BackHeader(title.ifEmpty { text.title }, on.close) {
                    if (marked.isNotEmpty()) IconAction(Icons.BookmarkSet, stringResource(R.string.read_unmark), { on.bookmarks(reading.bookmarks - marked.toSet()) })
                    else IconAction(Icons.Bookmark, stringResource(R.string.read_mark), {
                        on.bookmarks((reading.bookmarks + Bookmark(at.place, text.share(at.place), chapterTitle, text.snippet(at.place))).sortedBy { it.place })
                    })
                }
                Divider()
            }
        }
        AnimatedVisibility(
            menu, Modifier.align(Alignment.BottomCenter),
            enter = slideInVertically(Motion.base()) { it } + fadeIn(Motion.base()),
            exit = slideOutVertically(Motion.base()) { it } + fadeOut(Motion.base()),
        ) {
            Column(Modifier.fillMaxWidth().background(Studio.colors.surface).pointerInput(Unit) { detectTapGestures { } }.navigationBarsPadding()) {
                Divider()
                if (spots.isNotEmpty()) NextEdit(spots.size, Modifier.padding(start = 20.dp, end = 20.dp, top = 4.dp)) { menu = false; next() }
                if (tip && text.editable) Text(
                    stringResource(if (spots.isEmpty()) R.string.read_tip else R.string.read_tip_disputed),
                    Modifier.padding(horizontal = 20.dp, vertical = 8.dp), style = Type.small, color = Studio.colors.ink3,
                )
                JumpBar(text, at, Modifier.padding(horizontal = 20.dp))
                Row(Modifier.fillMaxWidth()) {
                    PanelAction(Icons.Contents, R.string.read_contents, Modifier.weight(1f)) { menu = false; over = "contents" }
                    PanelAction(Icons.Search, R.string.search, Modifier.weight(1f)) { menu = false; over = "search" }
                    PanelAction(Icons.Letters, R.string.read_look, Modifier.weight(1f)) { menu = false; viewing = true }
                }
            }
        }
    }

    AnimatedContent(
        over, transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.base()) }, label = "over",
    ) { shown ->
        when (shown) {
            "contents" -> ContentsPage(
                text, chapter, reading.bookmarks, spots, onNext = { over = ""; next() }, onBack = { over = "" },
                onGo = { over = ""; at.go(it) }, onRemove = { on.bookmarks(reading.bookmarks - it) },
            )
            "search" -> SearchPage(text, query, { query = it }, onBack = { over = "" }) { over = ""; at.go(it.place, it) }
        }
    }
    BackHandler(over.isNotEmpty()) { over = "" }

    if (viewing) LookSheet(look, theme, text.editable, on.look, on.theme) { viewing = false }
    note?.let { NoteSheet(text, it, look) { note = null } }
    PictureView(picture) { picture = null }

    byId[asked]?.let { edit ->
        EditSheet(edit, { on.decide(listOf(edit.id), it); decided = edit.disputed }, { on.rewrite(edit.id) }) { asked = "" }
    }
    held?.let { place ->
        val number = text.paragraphAt(place)
        val own = remember(text, byId, number) { if (number < 0) emptyList() else text.spots.filter { it.paragraph == number }.mapNotNull { byId[it.edit] } }
        ParagraphSheet(
            own, refusal = if (number >= 0) null else if (text.editable) R.string.read_fixed_paragraph else R.string.read_fixed_book,
            onEdit = { asked = it.id }, onCorrect = { on.correct(number) },
        ) { held = null; at.highlight = null }
    }
}

private fun BookText.snippet(place: Place): String {
    for (i in place.block until minOf(place.block + 6, blocks.size)) {
        val part = blocks[i].text.drop(if (i == place.block) place.offset else 0).replace('\n', ' ').trim()
        if (part.isNotEmpty()) return if (part.length <= 90) part else part.take(90).substringBeforeLast(' ') + "…"
    }
    return ""
}

@Composable
private fun BoxWithConstraintsScope.edges(look: Look): Edges {
    val cutout = WindowInsets.displayCutout.asPaddingValues()
    // На широком экране длинная строка читается плохо.
    val side = maxOf(SIDES[look.margins], (maxWidth - 640.dp) / 2)
    return Edges(side, maxOf(cutout.calculateTopPadding() + 10.dp, 28.dp), 44.dp)
}

@Composable
private fun BoxWithConstraintsScope.setter(text: BookText, look: Look, edges: Edges): Typesetter {
    val density = LocalDensity.current
    val resources = LocalResources.current
    val sheet = with(density) {
        Sheet(
            // От этих двух настроек строки не зависят.
            look.copy(volumeKeys = true, scroll = true),
            (maxWidth - edges.side * 2).roundToPx(), (maxHeight - edges.top - edges.bottom).roundToPx(), density.density, fontScale,
        )
    }
    return remember(text, sheet) { Typesetter(text, sheet, resources) }
}

@Composable
private fun Footer(
    chapter: String, page: Pair<Int, Int>?, at: Position, marked: Boolean,
    /** Переход к следующей правке; null — предлагать нечего. */
    onNext: (() -> Unit)?, modifier: Modifier,
) {
    val c = Studio.colors
    Row(
        modifier.fillMaxWidth().height(40.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        AnimatedContent(
            if (onNext != null) 2 else if (at.origin != null) 1 else 0, Modifier.weight(1f),
            transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) }, contentAlignment = Alignment.CenterStart, label = "footer",
        ) { shown ->
            when (shown) {
                2 -> TextAction(stringResource(R.string.read_next_edit)) { onNext?.invoke() }
                1 -> ReturnAction(at)
                else -> Text(chapter, Modifier.fillMaxWidth(), style = Type.nav, color = c.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        if (marked) Icon(Icons.BookmarkSet, stringResource(R.string.read_marked), Modifier.height(14.dp), tint = c.ink3)
        val percent = (at.share * 100).toInt()
        Text(
            if (page != null && page.second > 0) stringResource(R.string.read_page, page.first, page.second, percent)
            else stringResource(R.string.percent, percent),
            style = Type.nav, color = c.ink3,
        )
    }
}

@Composable
internal fun ReturnAction(at: Position) {
    val origin = at.origin ?: return
    TextAction(stringResource(R.string.read_return, (at.text.share(origin) * 100).toInt())) { at.back() }
}

@Composable
private fun PanelAction(icon: ImageVector, label: Int, modifier: Modifier, onClick: () -> Unit) = Column(
    modifier.pressable(scale = 0.94f, onClick = onClick).heightIn(min = 60.dp).padding(top = 9.dp, bottom = 8.dp),
    horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(3.dp),
) {
    Icon(icon, contentDescription = null, tint = Studio.colors.ink)
    Text(stringResource(label), style = Type.nav)
}
