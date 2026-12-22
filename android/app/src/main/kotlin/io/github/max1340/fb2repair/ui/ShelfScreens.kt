package io.github.max1340.fb2repair.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.clearText
import androidx.compose.foundation.text.input.rememberTextFieldState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.BookData
import io.github.max1340.fb2repair.data.TrashItem
import io.github.max1340.fb2repair.data.newTerms

private val Words = KeyboardOptions(capitalization = KeyboardCapitalization.Words, autoCorrectEnabled = false)
private val Sentence = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences)
private val Number = KeyboardOptions(keyboardType = KeyboardType.Number)

// -- корзина ------------------------------------------------------------------------------

@Composable
fun TrashScreen(
    items: List<TrashItem>?,
    onOpen: () -> Unit,
    onBack: () -> Unit,
    onRestore: (TrashItem) -> Unit,
    onDiscard: (TrashItem) -> Unit,
) {
    LaunchedEffect(Unit) { onOpen() }
    var asked by remember { mutableStateOf<TrashItem?>(null) }
    asked?.let { item ->
        ConfirmSheet(
            stringResource(R.string.trash_discard_title), stringResource(R.string.trash_discard_text, bookTitle(item)),
            stringResource(R.string.trash_discard), onConfirm = { onDiscard(item) }, onDismiss = { asked = null },
        )
    }
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        BackHeader(stringResource(R.string.trash), onBack)
        AnimatedContent(
            items?.isEmpty(),
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) },
            label = "trash",
        ) { empty ->
            when (empty) {
                null -> Unit
                true -> Message(stringResource(R.string.trash_empty_title), stringResource(R.string.trash_empty_text))
                false -> LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, end = 6.dp, bottom = 40.dp)) {
                    items(items.orEmpty(), key = { it.token }) { item ->
                        Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                            TrashRow(item, { onRestore(item) }, { asked = item })
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TrashRow(item: TrashItem, onRestore: () -> Unit, onDiscard: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 12.dp)) {
            Text(bookTitle(item), style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(
                if (item.damaged) stringResource(R.string.trash_damaged)
                else listOf(item.author, stringResource(R.string.trash_since, formatDate(item.removedAt, "dMMMM")))
                    .filter { it.isNotEmpty() }.joinToString(", "),
                style = Type.small, color = Studio.colors.ink3, maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
        }
        if (!item.damaged) IconAction(Icons.Undo, stringResource(R.string.trash_restore), onRestore)
        IconAction(Icons.Trash, stringResource(R.string.trash_discard), onDiscard)
    }
}

@Composable
private fun bookTitle(item: TrashItem) = item.title.ifEmpty { stringResource(R.string.untitled) }

// -- словарь ------------------------------------------------------------------------------

@Composable
fun DictionaryScreen(words: List<String>, onChange: (List<String>) -> Unit, onBack: () -> Unit) {
    val text = rememberTextFieldState()
    val add = {
        val fresh = newTerms(text.text.toString(), words)
        if (fresh.isNotEmpty()) onChange(fresh + words)
        text.clearText()
    }
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding().imePadding()) {
        BackHeader(stringResource(R.string.dictionary), onBack)
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(start = 20.dp, end = 6.dp, bottom = 40.dp)) {
            item(key = "field") {
                Column(Modifier.padding(end = 14.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(stringResource(R.string.dictionary_text), color = Studio.colors.ink2)
                    StudioField(
                        text, "", stringResource(R.string.dictionary_hint),
                        keyboard = Words.copy(imeAction = ImeAction.Done), onDone = add,
                    )
                    StudioButton(stringResource(R.string.dictionary_add), add, enabled = text.text.isNotBlank())
                }
            }
            items(words, key = { "word:$it" }) { word ->
                Row(
                    Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()).fillMaxWidth().heightIn(min = 52.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(word, Modifier.weight(1f), style = Type.item)
                    IconAction(Icons.Close, stringResource(R.string.dictionary_remove, word), { onChange(words - word) })
                }
            }
        }
    }
}

// -- данные книги -------------------------------------------------------------------------

@Composable
fun BookDataScreen(
    book: Book,
    saving: Boolean,
    onSave: (BookData, onDone: (Map<String, String>?) -> Unit) -> Unit,
    onBack: () -> Unit,
) {
    val title = rememberTextFieldState(book.title)
    val author = rememberTextFieldState(book.rawAuthor)
    val series = rememberTextFieldState(book.series)
    val number = rememberTextFieldState(book.seriesNo)
    var errors by remember { mutableStateOf(emptyMap<String, String>()) }
    Page(stringResource(R.string.book_data), onBack, bottom = {
        StudioButton(
            stringResource(if (saving) R.string.saving else R.string.save),
            {
                val data = BookData(title.text.toString(), author.text.toString(), series.text.toString(), number.text.toString())
                onSave(data) { result -> if (result == null) onBack() else errors = result }
            },
            primary = true, enabled = !saving,
        )
    }) {
        Column(Modifier.padding(top = 6.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            StudioField(title, stringResource(R.string.field_title), "", keyboard = Sentence, error = errors["title"].orEmpty())
            StudioField(author, stringResource(R.string.field_author), "", keyboard = Words, error = errors["author"].orEmpty())
            StudioField(series, stringResource(R.string.field_series), "", keyboard = Sentence, error = errors["series"].orEmpty())
            StudioField(number, stringResource(R.string.field_number), "", keyboard = Number, error = errors["series_no"].orEmpty())
        }
    }
}
