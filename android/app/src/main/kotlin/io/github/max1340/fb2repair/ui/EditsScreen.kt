package io.github.max1340.fb2repair.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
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
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Change
import io.github.max1340.fb2repair.data.Decision
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.Part
import io.github.max1340.fb2repair.data.ReviewState

enum class EditShelf { Disputed, All, Rejected }

/** Правки выбранной вкладки, в тексте или пояснении которых есть все слова запроса. */
internal fun findEdits(edits: List<Edit>, shelf: EditShelf, query: String): List<Edit> {
    val words = query.normalized().split(' ').filter { it.isNotEmpty() }
    return edits.filter { e ->
        when (shelf) {
            EditShelf.Disputed -> e.disputed
            EditShelf.All -> true
            EditShelf.Rejected -> e.decision == Decision.Rejected
        }
    }.filter { e ->
        words.isEmpty() || "${e.side(Change.Removed)} ${e.side(Change.Added)} ${e.reason} ${e.chapter}".normalized()
            .let { text -> words.all { it in text } }
    }
}

/** Текст «Было» ([Change.Removed]) или «Стало» ([Change.Added]) одной строкой. */
internal fun Edit.side(change: Change) =
    parts.filter { it.change == Change.Same || it.change == change }.joinToString("") { it.text }.trim()

/** Место правки с [around] знаками соседнего текста: длинный абзац в списке не читают. */
internal fun compact(parts: List<Part>, around: Int = 42): List<Part> = parts.mapIndexed { i, part ->
    val text = part.text.replace('\n', ' ')
    val first = i == 0
    val last = i == parts.lastIndex
    part.copy(
        text = when {
            part.change != Change.Same || first && last -> text
            first -> text.cutStart(around)
            last -> text.cutEnd(around)
            text.length > around * 2 + 8 -> text.cutEnd(around) + text.cutStart(around).removePrefix("…")
            else -> text
        }
    )
}

private fun String.cutStart(size: Int) =
    if (length <= size) this else "…" + takeLast(size).let { it.substringAfter(' ', it) }

private fun String.cutEnd(size: Int) =
    if (length <= size) this else take(size).let { it.substringBeforeLast(' ', it) } + "…"

@Composable
fun EditsScreen(
    state: ReviewState,
    onBack: () -> Unit,
    onReview: () -> Unit,
    onDecide: (List<String>, Decision) -> Unit,
    onAcceptAll: (List<String>) -> Unit,
    onRewrite: (id: String) -> Unit,
    onRetry: () -> Unit,
) {
    var chosen by rememberSaveable { mutableStateOf<EditShelf?>(null) }
    var searching by rememberSaveable { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    var opened by rememberSaveable { mutableStateOf("") }
    val list = rememberLazyListState()
    val loaded = !state.loading && state.error == null && state.book.isNotEmpty()
    val disputed = state.edits.filter { it.disputed }
    val closeSearch = { searching = false; query = "" }
    BackHandler(searching) { closeSearch() }

    // Вкладка выбирается один раз: после решения по последней спорной правке список не прыгает.
    LaunchedEffect(loaded) { if (loaded && chosen == null) chosen = if (disputed.isEmpty()) EditShelf.All else EditShelf.Disputed }
    val shelf = chosen ?: EditShelf.Disputed

    state.edits.firstOrNull { it.id == opened }?.let { edit ->
        EditSheet(edit, { onDecide(listOf(edit.id), it) }, { onRewrite(edit.id) }, onDismiss = { opened = "" })
    }

    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding().navigationBarsPadding().imePadding()) {
        AnimatedContent(
            searching, transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) }, label = "header",
        ) { search ->
            if (search) SearchField(query, { query = it }, closeSearch, R.string.edits_search_hint)
            else BackHeader(stringResource(R.string.book_edits), onBack) {
                if (state.edits.isNotEmpty()) IconAction(Icons.Search, stringResource(R.string.search), { searching = true })
            }
        }
        val mode = when {
            state.error != null -> "error"
            !loaded || chosen == null -> "loading"
            state.edits.isEmpty() -> "empty"
            else -> "edits"
        }
        AnimatedContent(
            mode, Modifier.weight(1f),
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) }, label = "edits",
        ) { shown ->
            when (shown) {
                "error" -> Message(
                    state.error.orEmpty().ifEmpty { stringResource(R.string.action_failed) }, "",
                    stringResource(R.string.retry), onRetry,
                )
                "loading" -> LoadingEdits()
                "empty" -> Message(stringResource(R.string.edits_none_title), stringResource(R.string.edits_none_text))
                else -> Column {
                    val rejected = state.edits.count { it.decision == Decision.Rejected }
                    Tabs(
                        listOf(
                            EditShelf.Disputed to stringResource(R.string.tab_disputed, disputed.size),
                            EditShelf.All to stringResource(R.string.tab_all, state.edits.size),
                            EditShelf.Rejected to stringResource(R.string.tab_rejected, rejected),
                        ),
                        shelf, { chosen = it }, Modifier.padding(horizontal = 20.dp),
                    )
                    val found = remember(state.edits, shelf, query) { findEdits(state.edits, shelf, query) }
                    LaunchedEffect(shelf, query) { list.scrollToItem(0) }
                    LazyColumn(Modifier.fillMaxSize(), list, PaddingValues(start = 20.dp, end = 20.dp, bottom = 24.dp)) {
                        if (found.isEmpty()) item(key = "nothing") {
                            Text(
                                stringResource(
                                    when {
                                        query.isNotBlank() -> R.string.empty_search
                                        shelf == EditShelf.Disputed -> R.string.edits_no_disputed
                                        else -> R.string.edits_no_rejected
                                    }
                                ),
                                Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()).padding(top = 28.dp),
                                color = Studio.colors.ink2,
                            )
                        }
                        items(found, key = { it.id }) { edit ->
                            Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                                EditRow(edit) { opened = edit.id }
                                Divider()
                            }
                        }
                    }
                }
            }
        }
        AnimatedVisibility(
            loaded && disputed.isNotEmpty() && !searching,
            enter = expandVertically(Motion.base()) + fadeIn(Motion.base()),
            exit = shrinkVertically(Motion.base()) + fadeOut(Motion.fast()),
        ) {
            Column(Modifier.padding(horizontal = 20.dp, vertical = 12.dp), Arrangement.spacedBy(8.dp)) {
                StudioButton(stringResource(R.string.review_one_by_one), onReview, primary = true)
                StudioButton(stringResource(R.string.accept_disputed), { onAcceptAll(disputed.map { it.id }) })
            }
        }
    }
}

@Composable
internal fun LoadingEdits() = Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
    Text(stringResource(R.string.edits_loading), color = Studio.colors.ink3)
}

@Composable
internal fun EditRow(edit: Edit, onClick: () -> Unit) {
    val spoken = spokenDiff(edit)
    Column(
        Modifier.fillMaxWidth().pressable(onClick = onClick).heightIn(min = 60.dp).padding(vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            diffText(compact(edit.parts), strike = true), Modifier.semantics { contentDescription = spoken },
            maxLines = 4, overflow = TextOverflow.Ellipsis,
        )
        val state = when {
            edit.covered -> R.string.edit_covered_state
            edit.decision == Decision.Pending -> R.string.edit_pending
            edit.decision == Decision.Rejected -> R.string.edit_rejected
            else -> null
        }
        Text(
            listOfNotNull(stringResource(kindName(edit.kind)), edit.chapter.ifEmpty { null }, state?.let { stringResource(it) })
                .joinToString(", "),
            style = Type.small, color = Studio.colors.ink3, maxLines = 1, overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun spokenDiff(edit: Edit): String {
    val short = edit.copy(parts = compact(edit.parts))
    return stringResource(R.string.edit_spoken, short.side(Change.Removed), short.side(Change.Added))
}

/** Одна правка целиком: решение можно поменять в любую сторону. */
@Composable
internal fun EditSheet(
    edit: Edit, onDecide: (Decision) -> Unit, onRewrite: () -> Unit, onDismiss: () -> Unit,
) = StudioSheet(onDismiss) { close ->
    Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()), Arrangement.spacedBy(14.dp)) {
        DiffBlock(edit, Type.body)
    }
    when {
        edit.locked -> Text(
            stringResource(if (edit.covered) R.string.edit_covered else R.string.edit_locked), Modifier.padding(vertical = 10.dp), style = Type.small, color = Studio.colors.ink3,
        )
        else -> Column(Modifier.padding(top = 12.dp), Arrangement.spacedBy(8.dp)) {
            if (edit.decision != Decision.Accepted)
                StudioButton(stringResource(R.string.accept), { close { onDecide(Decision.Accepted) } }, primary = true)
            if (edit.decision != Decision.Rejected)
                StudioButton(
                    stringResource(if (edit.decision == Decision.Accepted) R.string.edit_revert else R.string.reject),
                    { close { onDecide(Decision.Rejected) } },
                )
            StudioButton(stringResource(R.string.text_title), { close(onRewrite) })
        }
    }
}

/** «Было», «Стало» и причина правки. */
@Composable
internal fun DiffBlock(edit: Edit, style: TextStyle) {
    val c = Studio.colors
    val before = edit.parts.filter { it.change != Change.Added }
    val after = edit.parts.filter { it.change != Change.Removed }
    if (before.isNotEmpty()) Side(R.string.diff_before, diffText(before), style)
    if (before.isNotEmpty() && after.isNotEmpty()) Divider()
    if (after.isNotEmpty()) Side(R.string.diff_after, diffText(after), style)
    val kind = stringResource(kindName(edit.kind))
    Text(if (edit.reason.isEmpty()) kind else "$kind: ${edit.reason}", style = Type.small, color = c.ink3)
}

@Composable
private fun Side(label: Int, text: AnnotatedString, style: TextStyle) = Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
    Text(stringResource(label), style = Type.group, color = Studio.colors.ink2)
    Text(text, style = style)
}

@Composable
internal fun diffText(parts: List<Part>, strike: Boolean = false): AnnotatedString {
    val c = Studio.colors
    return remember(parts, strike, c) {
        val removed = SpanStyle(c.delInk, background = c.delBg, textDecoration = if (strike) TextDecoration.LineThrough else null)
        val added = SpanStyle(c.addInk, background = c.addBg)
        buildAnnotatedString {
            parts.forEachIndexed { i, part ->
                when (part.change) {
                    Change.Same -> append(part.text)
                    Change.Removed -> withStyle(removed) { append(part.text) }
                    Change.Added -> {
                        // В одной строке старое и новое слово не должны слипаться.
                        if (parts.getOrNull(i - 1)?.change == Change.Removed) append(' ')
                        withStyle(added) { append(part.text) }
                    }
                }
            }
        }
    }
}

internal fun kindName(kind: String) = when (kind) {
    "typography" -> R.string.kind_typography
    "proofread" -> R.string.kind_proofread
    "heading" -> R.string.kind_heading
    "ocr" -> R.string.kind_ocr
    "link" -> R.string.kind_link
    "metadata" -> R.string.kind_metadata
    "structure" -> R.string.kind_structure
    "manual" -> R.string.kind_manual
    else -> R.string.kind_other
}
