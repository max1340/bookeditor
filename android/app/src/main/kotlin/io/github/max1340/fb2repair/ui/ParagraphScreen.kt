package io.github.max1340.fb2repair.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.rememberTextFieldState
import androidx.compose.foundation.text.input.setTextAndPlaceCursorAtEnd
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.Paragraph

private val Prose = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences)

/** Абзац целиком, который пользователь правит сам. */
@Composable
fun ParagraphScreen(
    edit: Edit?,
    ready: Boolean,
    onLoad: suspend () -> Paragraph,
    onSave: (was: String, text: String, onDone: (error: String?) -> Unit) -> Unit,
    onBack: () -> Unit,
) {
    // Набранное переживает закрытие приложения системой: прочитанный текст запоминаем вместе с ним.
    var original by rememberSaveable { mutableStateOf<String?>(null) }
    var pending by rememberSaveable { mutableStateOf(false) }
    var refusal by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf("") }
    var saving by remember { mutableStateOf(false) }
    var leaving by remember { mutableStateOf(false) }
    val field = rememberTextFieldState()
    LaunchedEffect(ready) {
        if (ready && original == null) onLoad().let {
            if (it.error == null) {
                field.setTextAndPlaceCursorAtEnd(it.text)
                original = it.text
                pending = it.pending
            } else refusal = it.error
        }
    }
    val changed = original.let { it != null && field.text.toString() != it }
    val back = { if (changed && !saving) leaving = true else if (!saving) onBack() }
    BackHandler(changed || saving) { back() }
    if (leaving) ConfirmSheet(
        stringResource(R.string.text_leave_title), stringResource(R.string.text_leave_text),
        stringResource(R.string.text_leave), onConfirm = onBack, onDismiss = { leaving = false },
    )
    val failed = stringResource(R.string.action_failed)
    Page(stringResource(R.string.text_title), back, bottom = {
        if (refusal == null) StudioButton(
            stringResource(if (saving) R.string.saving else R.string.save),
            {
                saving = true
                error = ""
                onSave(original.orEmpty(), field.text.toString()) { problem ->
                    saving = false
                    if (problem == null) onBack() else error = problem.ifEmpty { failed }
                }
            },
            // Спорную правку можно принять и отсюда, ничего не меняя.
            primary = true, enabled = !saving && field.text.isNotBlank() && (changed || original != null && edit?.disputed == true),
        )
    }) {
        AnimatedContent(
            when {
                refusal != null -> "refusal"
                original == null -> "loading"
                else -> "text"
            },
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) }, label = "paragraph",
        ) { shown ->
            Column(Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 12.dp), Arrangement.spacedBy(12.dp)) {
                when (shown) {
                    "refusal" -> Text(refusal.orEmpty().ifEmpty { failed }, color = Studio.colors.ink2)
                    "loading" -> Text(stringResource(R.string.text_loading), color = Studio.colors.ink3)
                    else -> {
                        StudioField(
                            field, "", stringResource(R.string.text_title), keyboard = Prose, error = error, multiline = true,
                        )
                        if (edit?.disputed == true)
                            Text(stringResource(R.string.text_suggested), style = Type.small, color = Studio.colors.ink3)
                        if (pending) Text(stringResource(R.string.text_pending), style = Type.small, color = Studio.colors.ink3)
                    }
                }
            }
        }
    }
}
