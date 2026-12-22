package io.github.max1340.fb2repair.ui.reader

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.ui.Divider
import io.github.max1340.fb2repair.ui.EditRow
import io.github.max1340.fb2repair.ui.Studio
import io.github.max1340.fb2repair.ui.StudioButton
import io.github.max1340.fb2repair.ui.StudioSheet
import io.github.max1340.fb2repair.ui.TextAction
import io.github.max1340.fb2repair.ui.Type

/** Сколько спорных правок осталось и переход к следующей. */
@Composable
fun NextEdit(count: Int, modifier: Modifier = Modifier, onNext: () -> Unit) = Row(
    modifier.fillMaxWidth().heightIn(min = 48.dp), Arrangement.spacedBy(16.dp), Alignment.CenterVertically,
) {
    Text(pluralStringResource(R.plurals.disputed, count, count), Modifier.weight(1f), style = Type.small, color = Studio.colors.ink2)
    TextAction(stringResource(R.string.read_next_edit), onNext)
}

/**
 * Абзац, на котором задержали палец: что в нём исправлено и правка вручную.
 * [refusal] — почему исправить его нельзя.
 */
@Composable
fun ParagraphSheet(edits: List<Edit>, refusal: Int?, onEdit: (Edit) -> Unit, onCorrect: () -> Unit, onDismiss: () -> Unit) =
    StudioSheet(onDismiss) { close ->
        Text(stringResource(R.string.read_paragraph), style = Type.heading)
        if (edits.isNotEmpty()) Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
            edits.forEachIndexed { i, edit ->
                if (i > 0) Divider()
                EditRow(edit) { close { onEdit(edit) } }
            }
        }
        if (refusal != null) Text(stringResource(refusal), Modifier.padding(vertical = 10.dp), color = Studio.colors.ink2)
        else StudioButton(stringResource(R.string.text_title), { close(onCorrect) }, Modifier.padding(top = 8.dp), primary = true)
    }
