package io.github.max1340.fb2repair.ui

import android.text.format.Formatter
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyItemScope
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Author
import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.Check
import io.github.max1340.fb2repair.data.Files
import io.github.max1340.fb2repair.data.Fix
import io.github.max1340.fb2repair.data.OrderModel
import io.github.max1340.fb2repair.data.OrderState
import io.github.max1340.fb2repair.data.SameAuthor
import java.io.File

private enum class OrderTab { Books, Authors, Files }

/** «Порядок в библиотеке»: данные книг, одинаковые авторы, целость файлов. */
@Composable
fun OrderScreen(
    state: OrderState,
    on: OrderModel,
    /** ИИ подключён: проверки спросят и модель. */
    withAi: Boolean,
    autoMerge: Boolean,
    onAutoMerge: (Boolean) -> Unit,
    onBook: (id: String) -> Unit,
    /** Книги без автора или названия: их данные можно вписать вручную. */
    blank: List<Book>,
    onData: (id: String) -> Unit,
    onBack: () -> Unit,
) {
    var tab by rememberSaveable { mutableStateOf(OrderTab.Books) }
    LaunchedEffect(Unit) { on.openAuthors() }
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        BackHeader(stringResource(R.string.order), onBack)
        Tabs(
            listOf(
                OrderTab.Books to stringResource(R.string.order_books),
                OrderTab.Authors to stringResource(R.string.order_authors),
                OrderTab.Files to stringResource(R.string.order_files),
            ),
            tab, { tab = it }, Modifier.padding(horizontal = 20.dp),
        )
        AnimatedContent(
            tab, transitionSpec = { fadeIn(Motion.screenIn()) togetherWith fadeOut(Motion.screenOut()) }, label = "order",
        ) { shown ->
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 16.dp, bottom = 96.dp)) {
                when (shown) {
                    OrderTab.Books -> books(state, on, withAi, blank.filter { b -> state.fixes.none { it.id == b.id } }, onData)
                    OrderTab.Authors -> authors(state, on, withAi, autoMerge, onAutoMerge)
                    OrderTab.Files -> files(state, on, onBook)
                }
            }
        }
    }
}

// -- данные книг --------------------------------------------------------------------------

private fun LazyListScope.books(state: OrderState, on: OrderModel, withAi: Boolean, blank: List<Book>, onData: (String) -> Unit) {
    val check = state.books
    val left = if (check == null || check.running) emptyList() else blank
    item(key = "books") {
        Intro(
            when {
                check == null || check.running -> stringResource(R.string.order_books_text)
                state.booksError.isNotEmpty() -> stringResource(R.string.order_check_failed, state.booksError)
                state.fixes.isEmpty() && left.isNotEmpty() -> stringResource(R.string.order_books_no_clue)
                state.fixes.isEmpty() -> stringResource(R.string.order_books_fine)
                else -> pluralStringResource(R.plurals.order_books_found, state.fixes.size, state.fixes.size)
            },
            if (withAi && (check == null || check.running)) stringResource(R.string.order_books_ai) else "",
            check,
        ) {
            if (state.fixes.size > 1) StudioButton(
                stringResource(R.string.order_fix_all, state.fixes.size), { on.fix(state.fixes.map { it.id }) }, primary = true, enabled = !state.busy,
            )
            StudioButton(
                stringResource(if (check == null) R.string.order_check else R.string.order_check_again), on::checkBooks,
                primary = check == null, enabled = !state.busy,
            )
        }
    }
    items(state.fixes, key = { it.id }) { fix -> Moving { FixRow(fix, state.busy, { on.fix(listOf(fix.id)) }, { on.keep(fix.id) }) } }
    if (left.isNotEmpty()) {
        if (state.fixes.isNotEmpty()) title(R.string.order_books_manual)
        items(left, key = { "blank:${it.id}" }) { book ->
            Moving {
                Divider()
                LinkRow(book.title.ifEmpty { stringResource(R.string.untitled) }, "") { onData(book.id) }
            }
        }
    }
}

@Composable
private fun FixRow(fix: Fix, busy: Boolean, onFix: () -> Unit, onKeep: () -> Unit) {
    Divider()
    Column(Modifier.fillMaxWidth().padding(top = 14.dp, bottom = 4.dp), Arrangement.spacedBy(6.dp)) {
        Text(fix.title.ifEmpty { stringResource(R.string.untitled) }, style = Type.item)
        fix.changes.forEach { change ->
            Column {
                Text(stringResource(change.field.label()), style = Type.small, color = Studio.colors.ink3)
                Replaced(change.old, change.new)
            }
        }
        if (fix.origin == "ai") Text(stringResource(R.string.order_from_ai), style = Type.small, color = Studio.colors.ink3)
        if (fix.origin == "duplicate") Text(stringResource(R.string.order_from_twin), style = Type.small, color = Studio.colors.ink3)
        TwoActions(R.string.order_fix, onFix, R.string.order_keep, onKeep, busy)
    }
}

private fun Fix.Field.label() = when (this) {
    Fix.Field.Title -> R.string.field_title
    Fix.Field.Author -> R.string.field_author
    Fix.Field.Series -> R.string.field_series
}

/** Было и стало в цветах правок книги. */
@Composable
private fun Replaced(old: String, new: String) {
    val c = Studio.colors
    Text(
        buildAnnotatedString {
            if (old.isNotEmpty()) {
                withStyle(SpanStyle(c.delInk, background = c.delBg, textDecoration = TextDecoration.LineThrough)) { append(old) }
                append(' ')
            }
            withStyle(SpanStyle(c.addInk, background = c.addBg)) { append(new) }
        }
    )
}

// -- авторы -------------------------------------------------------------------------------

private fun LazyListScope.authors(state: OrderState, on: OrderModel, withAi: Boolean, autoMerge: Boolean, onAutoMerge: (Boolean) -> Unit) {
    val authors = state.authors ?: return
    item(key = "authors") {
        Intro(
            when {
                authors.same.isNotEmpty() -> stringResource(R.string.order_authors_found)
                authors.aiError.isNotEmpty() -> stringResource(R.string.order_check_failed, authors.aiError)
                else -> stringResource(R.string.order_authors_fine)
            },
            if (withAi && !authors.aiChecked && authors.all.size > 1) stringResource(R.string.order_authors_ai) else "",
            authors.ai,
        ) {
            if (withAi && authors.all.size > 1) StudioButton(
                stringResource(if (authors.aiChecked) R.string.order_ask_again else R.string.order_ask), on::askAuthors, enabled = !state.busy,
            )
        }
    }
    items(authors.same, key = { "same:${it.from.name}:${it.into.name}" }) { pair ->
        Moving { SameRow(pair, state.busy, { on.merge(pair.from.name, pair.into.name) }, { on.different(pair) }) }
    }
    item(key = "auto") {
        Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
            Divider()
            ToggleRow(R.string.order_auto, R.string.order_auto_text, autoMerge, onAutoMerge)
        }
    }
    if (authors.merged.isNotEmpty()) {
        title(R.string.order_merged)
        items(authors.merged, key = { "merged:${it.first}" }) { (from, to) ->
            Moving {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f).padding(vertical = 8.dp)) {
                        Text(to, style = Type.item)
                        Text(stringResource(R.string.order_was, from), style = Type.small, color = Studio.colors.ink3)
                    }
                    IconAction(Icons.Undo, stringResource(R.string.order_split, from), { on.unmerge(from) }, enabled = !state.busy)
                }
            }
        }
    }
    if (authors.all.size > 1) {
        title(R.string.order_all_authors)
        items(authors.all, key = { "author:${it.name}" }) { author -> Moving { AuthorRow(author, authors.all, on::merge) } }
    }
}

@Composable
private fun SameRow(pair: SameAuthor, busy: Boolean, onMerge: () -> Unit, onDifferent: () -> Unit) {
    Divider()
    Column(Modifier.fillMaxWidth().padding(top = 14.dp, bottom = 4.dp), Arrangement.spacedBy(6.dp)) {
        Replaced(pair.from.name, pair.into.name)
        Text(
            stringResource(R.string.order_counts, booksNumber(pair.from.books), booksNumber(pair.into.books)),
            style = Type.small, color = Studio.colors.ink3,
        )
        if (pair.reason.isNotEmpty()) Text(pair.reason, style = Type.small, color = Studio.colors.ink3)
        TwoActions(R.string.order_merge, onMerge, R.string.order_different, onDifferent, busy)
    }
}

@Composable
private fun AuthorRow(author: Author, all: List<Author>, onMerge: (from: String, into: String) -> Unit) {
    var choosing by remember { mutableStateOf(false) }
    if (choosing) ChoiceSheet(
        stringResource(R.string.order_merge_with, author.name),
        all.filter { it.name != author.name }.map { Choice(it.name, it.name, booksNumber(it.books)) },
        null, { onMerge(author.name, it) }, { choosing = false },
    )
    LinkRow(author.name, author.books.toString()) { choosing = true }
    Divider()
}

@Composable
private fun booksNumber(count: Int) = pluralStringResource(R.plurals.books_number, count, count)

// -- файлы --------------------------------------------------------------------------------

private fun LazyListScope.files(state: OrderState, on: OrderModel, onBook: (String) -> Unit) {
    val files = state.files
    item(key = "files") {
        val clean = files != null && files.damaged.isEmpty() && files.notes.isEmpty() && files.extras.isEmpty()
        Intro(
            when {
                files == null || files.check.running -> stringResource(R.string.order_files_text)
                files.error.isNotEmpty() -> stringResource(R.string.order_check_failed, files.error)
                files.cancelled -> stringResource(R.string.order_files_stopped)
                clean -> stringResource(R.string.order_files_fine)
                files.damaged.isEmpty() -> stringResource(R.string.order_files_books_fine)
                else -> stringResource(R.string.order_files_found, files.damaged.size, files.healthy)
            },
            "", files?.check, onStop = on::stopFiles,
        ) {
            StudioButton(
                stringResource(if (files == null) R.string.order_check else R.string.order_check_again), on::checkFiles,
                primary = files == null, enabled = !state.busy,
            )
        }
    }
    if (files == null || files.check.running) return
    items(files.damaged, key = { "book:${it.id}" }) { book ->
        Moving {
            Divider()
            Column(Modifier.fillMaxWidth().pressable { onBook(book.id) }.padding(vertical = 14.dp), Arrangement.spacedBy(4.dp)) {
                Text(book.title.ifEmpty { stringResource(R.string.untitled) }, style = Type.item)
                book.problems.forEach { Text(it, style = Type.small, color = Studio.colors.ink2) }
            }
        }
    }
    items(files.notes, key = { "note:$it" }) { note ->
        Moving {
            Divider()
            Text(note, Modifier.padding(vertical = 14.dp), color = Studio.colors.ink2)
        }
    }
    if (files.extras.isNotEmpty()) item(key = "extras") { Moving { Extras(files, state.busy, on::removeExtras) } }
}

@Composable
private fun Extras(files: Files, busy: Boolean, onRemove: () -> Unit) {
    val size = Formatter.formatShortFileSize(LocalContext.current, remember(files) { files.extras.sumOf { File(it).length() } })
    var asked by remember { mutableStateOf(false) }
    if (asked) ConfirmSheet(
        stringResource(R.string.order_extras_title),
        if (files.extraBooks > 0) stringResource(R.string.order_extras_with_books, files.extraBooks) else stringResource(R.string.order_extras_sure),
        stringResource(R.string.order_extras_remove), onConfirm = onRemove, onDismiss = { asked = false },
    )
    Divider()
    Column(Modifier.fillMaxWidth().padding(vertical = 14.dp), Arrangement.spacedBy(6.dp)) {
        Text(stringResource(R.string.order_extras, files.extras.size, size), style = Type.item)
        Text(stringResource(R.string.order_extras_text), Modifier.padding(bottom = 6.dp), style = Type.small, color = Studio.colors.ink2)
        StudioButton(stringResource(R.string.order_extras_remove), { asked = true }, enabled = !busy)
    }
}

// -- общее --------------------------------------------------------------------------------

/** Начало вкладки: что она делает или что нашла, ход проверки или кнопки. */
@Composable
private fun Intro(text: String, more: String, check: Check?, onStop: (() -> Unit)? = null, buttons: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(bottom = 16.dp), Arrangement.spacedBy(8.dp)) {
        Text(text, Modifier.semantics { liveRegion = LiveRegionMode.Polite }, color = Studio.colors.ink2)
        if (more.isNotEmpty()) Text(more, style = Type.small, color = Studio.colors.ink3)
        AnimatedContent(
            check?.running == true, Modifier.padding(top = 8.dp),
            transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) }, label = "check",
        ) { running ->
            Column(Modifier.fillMaxWidth(), Arrangement.spacedBy(10.dp)) {
                if (running) {
                    Text(
                        if (check == null || check.total == 0) stringResource(R.string.order_checking)
                        else stringResource(R.string.order_checked, check.done, check.total),
                    )
                    ProgressLine(check?.share ?: 0f)
                    if (onStop != null) StudioButton(stringResource(R.string.order_stop), onStop)
                } else buttons()
            }
        }
    }
}

@Composable
private fun TwoActions(first: Int, onFirst: () -> Unit, second: Int, onSecond: () -> Unit, busy: Boolean) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(28.dp)) {
        TextAction(stringResource(first)) { if (!busy) onFirst() }
        TextAction(stringResource(second)) { if (!busy) onSecond() }
    }
}

private fun LazyListScope.title(text: Int) = item(key = "title:$text") {
    Text(
        stringResource(text), Modifier.padding(top = 18.dp, bottom = 4.dp).semantics { heading() },
        style = Type.group, color = Studio.colors.ink2,
    )
}

@Composable
private fun LazyItemScope.Moving(content: @Composable () -> Unit) =
    Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) { content() }
