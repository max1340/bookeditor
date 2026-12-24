package io.github.max1340.fb2repair.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.SharedTransitionScope
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyGridItemSpanScope
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.rememberTextFieldState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SheetValue
import androidx.compose.material3.Text
import androidx.compose.material3.rememberBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.LibraryState
import io.github.max1340.fb2repair.data.ShelfLook
import io.github.max1340.fb2repair.data.ShelfOrder
import kotlinx.coroutines.launch

enum class Shelf { All, Drafts, Ready }

/** Книги выбранной вкладки, подходящие под запрос: группы по авторам или одна группа без заголовка (null). */
internal fun shelve(books: List<Book>, shelf: Shelf, query: String, order: ShelfOrder = ShelfOrder.Author): List<Pair<String?, List<Book>>> {
    val words = query.normalized().split(' ').filter { it.isNotEmpty() }
    val found = books
        .filter { shelf == Shelf.All || it.draft == (shelf == Shelf.Drafts) }
        .filter { b -> "${b.title} ${b.author} ${b.group}".normalized().let { text -> words.all { it in text } } }
    if (found.isEmpty()) return emptyList()
    return when (order) {
        ShelfOrder.Author -> found.groupBy { it.group }.toList().sortedBy { it.first.normalized() }
            .map { (author, list) -> author to list.sortedBy { it.title.normalized() } }
        ShelfOrder.Title -> listOf(null to found.sortedBy { it.title.normalized() })
        ShelfOrder.New -> listOf(null to found.sortedByDescending { it.addedAt })
    }
}

internal fun String.normalized() = lowercase().replace('ё', 'е').trim()

@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
fun SharedTransitionScope.LibraryScreen(
    state: LibraryState,
    visibility: AnimatedVisibilityScope,
    onAdd: () -> Unit,
    onOpen: (Book) -> Unit,
    /** Книга, которую читали последней, и сколько в ней прочитано, в процентах. */
    current: Pair<Book, Int>?,
    onRead: (Book) -> Unit,
    onQueue: () -> Unit,
    onRetry: () -> Unit,
    onSaveAll: () -> Unit,
    look: ShelfLook,
    onLook: (ShelfLook) -> Unit,
) {
    var viewing by remember { mutableStateOf(false) }
    if (viewing) ShelfSheet(look, onLook) { viewing = false }
    var shelf by rememberSaveable { mutableStateOf(Shelf.All) }
    var searching by rememberSaveable { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    val list = rememberLazyGridState()
    val closeSearch = { searching = false; query = "" }

    BackHandler(searching) { closeSearch() }

    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding().imePadding()) {
        AnimatedContent(
            searching,
            transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) },
            label = "header",
        ) { search ->
            if (search) SearchField(query, { query = it }, closeSearch)
            else Header(stringResource(R.string.nav_library)) {
                if (state.books.isNotEmpty()) {
                    IconAction(Icons.Search, stringResource(R.string.search), { searching = true })
                    IconAction(Icons.Sort, stringResource(R.string.shelf_view), { viewing = true })
                }
                IconAction(Icons.Plus, stringResource(R.string.add_book), onAdd)
            }
        }

        val mode = when {
            state.error.isNotEmpty() -> "error"
            state.loading -> "loading"
            state.books.isEmpty() -> "empty"
            else -> "books"
        }
        AnimatedContent(
            mode,
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) },
            label = "library",
        ) { shown ->
            when (shown) {
                "error" -> Message(state.error, "", stringResource(R.string.retry), onRetry)
                "loading" -> Loading()
                "empty" -> if (state.queue.isEmpty()) Message(
                    stringResource(R.string.empty_title), stringResource(R.string.empty_text),
                    stringResource(R.string.add_book), onAdd,
                ) else Message(
                    stringResource(R.string.empty_title), stringResource(R.string.empty_waiting),
                    stringResource(R.string.open_queue), onQueue,
                )
                else -> Column {
                    val drafts = state.books.count { it.draft }
                    Tabs(
                        listOf(
                            Shelf.All to stringResource(R.string.tab_all, state.books.size),
                            Shelf.Drafts to stringResource(R.string.tab_drafts, drafts),
                            Shelf.Ready to stringResource(R.string.tab_ready, state.books.size - drafts),
                        ),
                        shelf, { shelf = it }, Modifier.padding(horizontal = 20.dp),
                    )
                    val groups = remember(state.books, shelf, query, look.order) { shelve(state.books, shelf, query, look.order) }
                    LaunchedEffect(shelf, query, look) { list.scrollToItem(0) }
                    LazyVerticalGrid(
                        if (look.covers) GridCells.Adaptive(96.dp) else GridCells.Fixed(1), Modifier.fillMaxSize(), list,
                        PaddingValues(start = 20.dp, end = 20.dp, bottom = 24.dp), horizontalArrangement = Arrangement.spacedBy(16.dp),
                    ) {
                        val line: LazyGridItemSpanScope.() -> GridItemSpan = { GridItemSpan(maxLineSpan) }
                        if (groups.isEmpty()) item(key = "nothing", span = line) {
                            Text(
                                stringResource(if (query.isBlank()) R.string.empty_filter else R.string.empty_search),
                                Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()).padding(top = 28.dp),
                                color = Studio.colors.ink2,
                            )
                        }
                        if (current != null && shelf == Shelf.All && query.isBlank()) item(key = "current", span = line) {
                            CurrentBook(
                                current.first, current.second,
                                Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()),
                            ) { onRead(current.first) }
                        }
                        val settled = state.books.count { it.canSave && it.pending == 0 }
                        if (shelf == Shelf.Drafts && query.isBlank() && settled > 1) item(key = "saveAll", span = line) {
                            StudioButton(
                                if (state.saving) stringResource(R.string.saving) else stringResource(R.string.save_all, settled), onSaveAll,
                                Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()).padding(top = 16.dp),
                                enabled = !state.saving,
                            )
                        }
                        groups.forEach { (author, books) ->
                            if (author != null) item(key = "author:$author", span = line, contentType = "author") {
                                Text(
                                    author.ifEmpty { stringResource(R.string.unknown_author) },
                                    Modifier
                                        .animateItem(Motion.base(), Motion.slow(), Motion.fast())
                                        .padding(top = 18.dp, bottom = 2.dp)
                                        .semantics { heading() },
                                    style = Type.group, color = Studio.colors.ink2,
                                )
                            }
                            items(books.size, key = { books[it].id }, contentType = { look.covers }) { i ->
                                val move = Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())
                                if (look.covers) BookTile(books[i], visibility, move) { onOpen(books[i]) }
                                else Column(move) {
                                    if (i > 0) Divider()
                                    BookRow(books[i], visibility, named = author == null) { onOpen(books[i]) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/** Книга, чтение которой можно продолжить одним касанием. */
@Composable
private fun CurrentBook(book: Book, percent: Int, modifier: Modifier, onClick: () -> Unit) {
    val c = Studio.colors
    Column(modifier.padding(top = 16.dp)) {
        Text(stringResource(R.string.reading_now), Modifier.semantics { heading() }, style = Type.group, color = c.ink2)
        Row(
            Modifier.fillMaxWidth().pressable(onClick = onClick).padding(vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Cover(book.title, book.author, book.cover, 64.dp, 92.dp)
            Column(Modifier.weight(1f), Arrangement.spacedBy(4.dp)) {
                Text(book.title.ifEmpty { stringResource(R.string.untitled) }, style = Type.heading, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (book.author.isNotEmpty()) Text(book.author, style = Type.small, color = c.ink2, maxLines = 1, overflow = TextOverflow.Ellipsis)
                val left = if (book.pending == 0) null else pluralStringResource(R.plurals.disputed, book.pending, book.pending)
                Text(listOfNotNull(stringResource(R.string.read_done, percent), left).joinToString(", "), Modifier.padding(top = 4.dp), style = Type.small, color = c.ink3)
                ProgressLine(percent / 100f)
            }
        }
        Divider()
    }
}

@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
private fun SharedTransitionScope.BookRow(book: Book, visibility: AnimatedVisibilityScope, named: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().pressable(onClick = onClick).padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Cover(
            book.title, book.author, book.cover, 42.dp, 60.dp,
            Modifier.sharedElement(
                rememberSharedContentState("cover:${book.id}"), visibility,
                boundsTransform = { _, _ -> Motion.slow() },
            ),
        )
        Column(Modifier.weight(1f)) {
            Text(book.title.ifEmpty { stringResource(R.string.untitled) }, style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis)
            // Без заголовков с авторами автора называет сама строка.
            if (named && book.author.isNotEmpty()) Text(book.author, style = Type.small, color = Studio.colors.ink2, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(bookDetails(book), style = Type.small, color = Studio.colors.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

/** Книга обложкой: подробности — только те, что требуют внимания. */
@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
private fun SharedTransitionScope.BookTile(book: Book, visibility: AnimatedVisibilityScope, modifier: Modifier, onClick: () -> Unit) {
    Column(modifier.fillMaxWidth().pressable(onClick = onClick).padding(top = 10.dp, bottom = 8.dp)) {
        BoxWithConstraints {
            Cover(
                book.title, book.author, book.cover, maxWidth, maxWidth * 1.45f,
                Modifier.sharedElement(
                    rememberSharedContentState("cover:${book.id}"), visibility,
                    boundsTransform = { _, _ -> Motion.slow() },
                ),
            )
        }
        Text(
            book.title.ifEmpty { stringResource(R.string.untitled) }, Modifier.padding(top = 8.dp),
            style = Type.tab, fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis,
        )
        bookState(book)?.let { Text(it, style = Type.small, color = Studio.colors.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis) }
    }
}

@Composable
private fun ShelfSheet(look: ShelfLook, onLook: (ShelfLook) -> Unit, onDismiss: () -> Unit) = StudioSheet(onDismiss) {
    Text(stringResource(R.string.shelf_view), style = Type.heading)
    Options(
        R.string.shelf_order,
        listOf(ShelfOrder.Author to R.string.shelf_by_author, ShelfOrder.Title to R.string.shelf_by_title, ShelfOrder.New to R.string.shelf_by_new),
        look.order,
    ) { onLook(look.copy(order = it)) }
    Options(R.string.shelf_layout, listOf(false to R.string.shelf_list, true to R.string.shelf_covers), look.covers) { onLook(look.copy(covers = it)) }
}

/** Вторая строка книги: сначала то, что требует внимания, затем формат и число правок. */
@Composable
private fun bookDetails(book: Book): String = buildList {
    bookState(book)?.let(::add)
    if (book.unfinished) add(stringResource(R.string.status_unfinished))
    if (book.format.isNotEmpty()) add(book.format)
    if (book.edits > 0) add(pluralStringResource(R.plurals.edits, book.edits, book.edits))
}.joinToString(", ")

@Composable
private fun bookState(book: Book): String? = when {
    book.missing -> stringResource(R.string.status_missing)
    book.status == "error" -> stringResource(R.string.status_error)
    book.status == "stopped" || book.status == "paused" -> stringResource(R.string.status_paused)
    book.pending > 0 -> stringResource(R.string.status_review, book.pending)
    book.draft -> stringResource(R.string.status_draft)
    else -> null
}

// -- общее для экранов --------------------------------------------------------------------

@Composable
fun Header(title: String, actions: @Composable () -> Unit = {}) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(start = 20.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, Modifier.weight(1f).semantics { heading() }, style = Type.title)
        actions()
    }
}

@Composable
internal fun SearchField(query: String, onQuery: (String) -> Unit, onClose: () -> Unit, hint: Int = R.string.search_hint) {
    val focus = remember { FocusRequester() }
    val text = rememberTextFieldState(query)
    val style = Type.body.copy(fontSize = Type.heading.fontSize)
    LaunchedEffect(Unit) { focus.requestFocus() }
    LaunchedEffect(text) { snapshotFlow { text.text.toString() }.collect(onQuery) }
    val c = Studio.colors
    Row(
        Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(start = 20.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicTextField(
            text,
            Modifier.weight(1f).focusRequester(focus),
            lineLimits = TextFieldLineLimits.SingleLine,
            textStyle = style.copy(color = c.ink),
            cursorBrush = SolidColor(c.ink),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            decorator = { field ->
                Box {
                    if (text.text.isEmpty()) Text(stringResource(hint), color = c.ink3, style = style)
                    field()
                }
            },
        )
        IconAction(Icons.Close, stringResource(R.string.close_search), onClose)
    }
}

@Composable
fun Divider() {
    Spacer(Modifier.fillMaxWidth().height(1.dp).background(Studio.colors.line))
}

@Composable
fun Message(
    title: String, text: String,
    action: String = "", onAction: () -> Unit = {},
    second: String = "", onSecond: () -> Unit = {},
) {
    Column(
        Modifier.fillMaxSize().padding(horizontal = 32.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Text(title, style = if (text.isEmpty()) Type.body else Type.title.copy(fontSize = Type.title.fontSize * 0.85f), textAlign = TextAlign.Center)
        if (text.isNotEmpty()) Text(text, Modifier.padding(top = 8.dp), color = Studio.colors.ink2, textAlign = TextAlign.Center)
        if (action.isNotEmpty()) StudioButton(action, onAction, Modifier.padding(top = 24.dp), primary = true)
        if (second.isNotEmpty()) StudioButton(second, onSecond, Modifier.padding(top = 10.dp))
    }
}

/** Вопрос на нижней панели: действие, при необходимости второе и отмена. */
@Composable
fun ConfirmSheet(
    title: String, text: String,
    action: String, onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    second: String = "", onSecond: () -> Unit = {},
) = StudioSheet(onDismiss) { close ->
    Text(title, style = Type.heading)
    Text(text, Modifier.padding(bottom = 10.dp), color = Studio.colors.ink2)
    StudioButton(action, { close(onConfirm) }, primary = true)
    if (second.isNotEmpty()) StudioButton(second, { close(onSecond) })
    StudioButton(stringResource(R.string.cancel), { close {} })
}

/** Нижняя панель. close сначала убирает её с экрана, потом выполняет действие. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StudioSheet(onDismiss: () -> Unit, scrim: Color = Studio.colors.scrim, content: @Composable ColumnScope.(close: (then: () -> Unit) -> Unit) -> Unit) {
    val c = Studio.colors
    val sheet = rememberBottomSheetState(SheetValue.Hidden, setOf(SheetValue.Hidden, SheetValue.Expanded))
    val scope = rememberCoroutineScope()
    val close = { then: () -> Unit ->
        scope.launch { sheet.hide() }.invokeOnCompletion { onDismiss(); then() }
        Unit
    }
    ModalBottomSheet(
        onDismiss, sheetState = sheet, containerColor = c.surface, scrimColor = scrim,
        shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
    ) {
        Column(
            Modifier.verticalScroll(rememberScrollState()).padding(start = 20.dp, end = 20.dp, bottom = 12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            content(close)
        }
    }
}

/** Запуск движка занимает секунды, поэтому показываем строку, а не пустой экран. */
@Composable
private fun Loading() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Text(stringResource(R.string.starting), color = Studio.colors.ink3)
    }
}
