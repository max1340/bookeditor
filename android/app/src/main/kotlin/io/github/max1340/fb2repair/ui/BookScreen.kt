package io.github.max1340.fb2repair.ui

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.SharedTransitionScope
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Book
import io.github.max1340.fb2repair.data.Decision
import java.io.File
import java.util.Locale

@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
fun SharedTransitionScope.BookScreen(
    book: Book,
    visibility: AnimatedVisibilityScope,
    onBack: () -> Unit,
    saving: Boolean,
    exporting: Boolean,
    canRepair: Boolean,
    /** Сколько прочитано, в процентах; null — книгу не открывали. */
    read: Int?,
    onRead: () -> Unit,
    onSave: (pending: Decision?) -> Unit,
    onEdits: () -> Unit,
    onReview: () -> Unit,
    onData: () -> Unit,
    onUsage: () -> Unit,
    onRepairAgain: () -> Unit,
    /** null — закончить вычитку с ИИ сейчас нельзя. */
    onResumeAi: (() -> Unit)?,
    resuming: Boolean,
    onShare: (format: String) -> Unit,
    onSaveTo: (format: String, target: Uri) -> Unit,
    onRemove: () -> Unit,
) {
    val c = Studio.colors
    var confirm by remember { mutableStateOf(false) }
    if (confirm) ConfirmSheet(
        stringResource(R.string.draft_remove_title), stringResource(R.string.draft_remove_text),
        stringResource(R.string.draft_remove), onConfirm = onRemove, onDismiss = { confirm = false },
    )
    var ask by remember { mutableStateOf(false) }
    if (ask) ConfirmSheet(
        stringResource(R.string.save_pending_title), stringResource(R.string.save_pending_text, book.pending),
        stringResource(R.string.save_without), onConfirm = { onSave(Decision.Rejected) }, onDismiss = { ask = false },
        second = stringResource(R.string.save_accepting), onSecond = { onSave(Decision.Accepted) },
    )
    var again by remember { mutableStateOf(false) }
    if (again) ConfirmSheet(
        stringResource(R.string.again_title), stringResource(R.string.again_text),
        stringResource(R.string.again_action), onConfirm = onRepairAgain, onDismiss = { again = false },
    )
    var rest by remember { mutableStateOf(false) }
    if (rest && onResumeAi != null) ConfirmSheet(
        stringResource(R.string.rest_title), stringResource(R.string.rest_text),
        stringResource(R.string.rest_action), onConfirm = onResumeAi, onDismiss = { rest = false },
    )
    // Пока открыт системный выбор папки, Android может закрыть приложение: формат переживает и это.
    var savingAs by rememberSaveable { mutableStateOf(book.format) }
    val place = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { target ->
        if (target != null) onSaveTo(savingAs, target)
    }
    val saveAs = { format: String ->
        savingAs = format
        place.launch(File(book.outputPath).nameWithoutExtension + "." + format.lowercase())
    }
    var sheet by remember { mutableStateOf("") }
    if (sheet.isNotEmpty()) ChoiceSheet(
        stringResource(if (sheet == "share") R.string.share else R.string.save_to_phone),
        book.formats.map { format ->
            Choice(format, format, stringResource(if (format == book.format) R.string.copy_own else R.string.copy_converted, format))
        },
        null, if (sheet == "share") onShare else saveAs, { sheet = "" },
    )
    Column(Modifier.fillMaxSize().background(c.app).statusBarsPadding().navigationBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp)) {
            IconAction(Icons.Back, stringResource(R.string.back), onBack)
            Spacer(Modifier.weight(1f))
            IconAction(Icons.Edit, stringResource(R.string.book_data), onData)
            IconAction(Icons.Trash, stringResource(R.string.remove), { if (book.draft) confirm = true else onRemove() })
        }
        Column(
            Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Cover(
                book.title, book.author, book.cover, 112.dp, 162.dp,
                Modifier.sharedElement(
                    rememberSharedContentState("cover:${book.id}"), visibility,
                    boundsTransform = { _, _ -> Motion.slow() },
                ),
            )
            Text(
                book.title.ifEmpty { stringResource(R.string.untitled) },
                Modifier.padding(top = 16.dp).semantics { heading() },
                style = Type.title.copy(fontSize = 24.sp), textAlign = TextAlign.Center,
            )
            Text(
                book.author.ifEmpty { stringResource(R.string.unknown_author) },
                Modifier.padding(top = 4.dp, bottom = 24.dp), color = c.ink2, textAlign = TextAlign.Center,
            )
            if (!book.missing) StudioButton(
                if (read == null) stringResource(R.string.read) else stringResource(R.string.read_on, read),
                onRead, Modifier.padding(bottom = 20.dp), primary = !book.draft && !book.unsaved,
            )
            Divider()
            LinkRow(
                stringResource(R.string.book_edits),
                if (book.pending > 0) stringResource(R.string.edits_with_disputed, book.edits, book.pending) else book.edits.toString(),
                onEdits,
            )
            if (book.unfinished && onResumeAi != null) {
                Divider()
                LinkRow(
                    stringResource(R.string.rest), stringResource(if (resuming) R.string.ai_checking else R.string.rest_state),
                ) { if (!resuming) rest = true }
            }
            Fact(
                R.string.book_state,
                stringResource(
                    when {
                        book.draft -> R.string.state_draft
                        book.unsaved -> R.string.state_changed
                        else -> R.string.state_ready
                    }
                ),
            )
            Fact(R.string.book_series, listOf(book.series, book.seriesNo).filter { it.isNotEmpty() }.joinToString(", "))
            Fact(R.string.book_format, book.format)
            Fact(R.string.book_language, languageName(book.language))
            Fact(R.string.book_source, stringResource(if (book.sourceKept) R.string.source_kept else R.string.source_missing))
            if (book.cost != null) {
                Divider()
                LinkRow(stringResource(R.string.usage), money(book.cost), onUsage)
            }
            if (canRepair) {
                Divider()
                LinkRow(stringResource(R.string.again), "") { again = true }
            }
        }
        AnimatedContent(
            when {
                (book.draft || book.unsaved) && book.pending > 0 -> "review"
                book.draft || book.unsaved -> "save"
                book.outputPath.isNotEmpty() -> "share"
                else -> ""
            },
            transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) },
            label = "action",
        ) { action ->
            val margins = Modifier.padding(horizontal = 20.dp, vertical = 12.dp)
            val save = stringResource(if (saving) R.string.saving else R.string.save_book)
            val canSave = !saving && book.status == "done"
            when (action) {
                "review" -> Column(margins, Arrangement.spacedBy(8.dp)) {
                    StudioButton(stringResource(R.string.review_edits), onReview, primary = true, enabled = canSave)
                    StudioButton(save, { ask = true }, enabled = canSave)
                }
                "save" -> StudioButton(save, { onSave(null) }, margins, primary = true, enabled = canSave)
                "share" -> Column(margins, Arrangement.spacedBy(8.dp)) {
                    StudioButton(
                        stringResource(if (exporting) R.string.exporting else R.string.share),
                        { if (book.formats.size > 1) sheet = "share" else onShare(book.format) }, enabled = !exporting,
                    )
                    StudioButton(
                        stringResource(R.string.save_to_phone),
                        { if (book.formats.size > 1) sheet = "save" else saveAs(book.format) }, enabled = !exporting,
                    )
                }
            }
        }
    }
}

@Composable
private fun Fact(label: Int, value: String) {
    if (value.isEmpty()) return
    Divider()
    Row(Modifier.fillMaxWidth().padding(vertical = 12.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        Text(stringResource(label), style = Type.tab, color = Studio.colors.ink3)
        Text(value, Modifier.weight(1f), style = Type.tab, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.End)
    }
}

internal fun languageName(code: String): String =
    if (code.isEmpty()) "" else Locale.forLanguageTag(code).getDisplayLanguage(Locale.getDefault())
        .replaceFirstChar { it.titlecase(Locale.getDefault()) }
