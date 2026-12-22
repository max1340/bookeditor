package io.github.max1340.fb2repair.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Estimate
import io.github.max1340.fb2repair.data.LibraryState
import io.github.max1340.fb2repair.data.OutputChoice
import io.github.max1340.fb2repair.data.QueueItem
import io.github.max1340.fb2repair.data.RunProgress
import io.github.max1340.fb2repair.data.RunResult
import io.github.max1340.fb2repair.data.Scenario

class QueueActions(
    val add: () -> Unit,
    val run: () -> Unit,
    val stop: () -> Unit,
    val remove: (QueueItem) -> Unit,
    val scenario: (Scenario) -> Unit,
    val connect: () -> Unit,
    val models: () -> Unit,
    val retry: (List<String>) -> Unit,
    val library: () -> Unit,
    val output: (OutputChoice) -> Unit,
    val language: (QueueItem, String) -> Unit,
)

@Composable
fun QueueScreen(state: LibraryState, on: QueueActions) {
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        Header(stringResource(R.string.nav_queue)) {
            IconAction(Icons.Plus, stringResource(R.string.add_book), on.add)
        }
        AnimatedContent(
            state.queue.isEmpty(),
            Modifier.weight(1f),
            transitionSpec = { fadeIn(Motion.slow()) togetherWith fadeOut(Motion.fast()) },
            label = "queue",
        ) { empty ->
            if (!empty) Queue(state, on)
            else if (state.finished != null) Finished(state.finished, on)
            else Message(
                stringResource(R.string.queue_empty_title), stringResource(R.string.queue_empty_text),
                stringResource(R.string.add_book), on.add,
            )
        }
        AnimatedVisibility(
            state.queue.isNotEmpty(),
            enter = fadeIn(Motion.base()) + expandVertically(Motion.base()),
            exit = fadeOut(Motion.fast()) + shrinkVertically(Motion.base()),
        ) {
            Column(Modifier.padding(horizontal = 20.dp, vertical = 12.dp)) {
                AnimatedVisibility(state.running) { Progress(state.progress) }
                when {
                    state.running -> StudioButton(stringResource(R.string.queue_stop), on.stop)
                    state.ai.scenario.usesAi && !state.ai.connected ->
                        StudioButton(stringResource(R.string.ai_connect), on.connect, primary = true)
                    state.ai.scenario.usesAi && !state.ai.ready ->
                        StudioButton(stringResource(R.string.ai_model_choose), on.models, primary = true)
                    else -> StudioButton(
                        stringResource(if (state.starting) R.string.ai_checking else R.string.queue_run),
                        on.run, primary = true, enabled = !state.starting,
                    )
                }
            }
        }
    }
}

@Composable
private fun Queue(state: LibraryState, on: QueueActions) {
    var asked by remember { mutableStateOf<QueueItem?>(null) }
    asked?.let { item ->
        ChoiceSheet(
            stringResource(R.string.language_title),
            listOf(
                Choice("", stringResource(R.string.language_auto), languageName(item.language)),
                Choice("ru", stringResource(R.string.language_ru)),
                Choice("en", stringResource(R.string.language_en)),
                Choice("generic", stringResource(R.string.language_other), stringResource(R.string.language_other_text)),
            ),
            item.chosenLanguage, { on.language(item, it) }, { asked = null },
        )
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(start = 20.dp, bottom = 16.dp)) {
        items(state.queue, key = { it.id }) { item ->
            Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast())) {
                QueueRow(item, state.output.of(item.format), idle = !state.running, onOpen = { asked = item }, onRemove = { on.remove(item) })
            }
        }
        if (!state.running) item(key = "scenario") {
            Column(Modifier.animateItem(Motion.base(), Motion.slow(), Motion.fast()).padding(end = 20.dp, top = 20.dp)) {
                Plan(state, on)
            }
        }
    }
}

/** Что сделать с книгами: сценарий, модель и смета. */
@Composable
private fun Plan(state: LibraryState, on: QueueActions) {
    val scenario = state.ai.scenario
    Text(stringResource(R.string.plan_title), Modifier.semantics { heading() }, style = Type.group, color = Studio.colors.ink2)
    Tabs(
        listOf(
            Scenario.Fast to stringResource(R.string.scenario_fast),
            Scenario.Full to stringResource(R.string.scenario_full),
            Scenario.NoAi to stringResource(R.string.scenario_no_ai),
        ),
        scenario, on.scenario,
    )
    AnimatedContent(
        scenario,
        transitionSpec = { fadeIn(Motion.base()) togetherWith fadeOut(Motion.fast()) },
        label = "scenarioText",
    ) { shown ->
        Text(
            stringResource(
                when (shown) {
                    Scenario.Fast -> R.string.scenario_fast_text
                    Scenario.Full -> R.string.scenario_full_text
                    Scenario.NoAi -> R.string.scenario_no_ai_text
                }
            ),
            Modifier.fillMaxWidth().padding(vertical = 12.dp), style = Type.small, color = Studio.colors.ink3,
        )
    }
    var choosing by remember { mutableStateOf(false) }
    if (choosing) OutputSheet(state.output, on.output) { choosing = false }
    Divider()
    LinkRow(stringResource(R.string.output), outputName(state.output)) { choosing = true }
    AnimatedVisibility(
        scenario.usesAi && state.ai.connected,
        enter = fadeIn(Motion.base()) + expandVertically(Motion.base()),
        exit = fadeOut(Motion.fast()) + shrinkVertically(Motion.base()),
    ) {
        Column(Modifier.animateContentSize(Motion.base())) {
            Divider()
            LinkRow(
                stringResource(R.string.ai_model),
                state.ai.modelName.ifEmpty { stringResource(R.string.ai_model_none) }, on.models,
            )
            state.estimate?.let { estimate ->
                Divider()
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(stringResource(R.string.estimate), Modifier.weight(1f))
                    Text(estimateText(estimate), style = Type.item)
                }
                if (estimate.warning.isNotEmpty())
                    Text(estimate.warning, Modifier.padding(bottom = 8.dp), style = Type.small, color = Studio.colors.ink2)
            }
        }
    }
}

@Composable
private fun estimateText(e: Estimate): String = when {
    e.free -> stringResource(R.string.estimate_free)
    e.low == null || e.high == null -> stringResource(R.string.price_unknown)
    usd(e.low) == usd(e.high) -> stringResource(R.string.estimate_about, usd(e.high))
    else -> stringResource(R.string.estimate_range, usd(e.low), usd(e.high))
}

@Composable
private fun Progress(progress: RunProgress) {
    Column(Modifier.padding(bottom = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row {
            Text(
                if (progress.waiting) stringResource(R.string.run_waiting) else progress.eta,
                Modifier.weight(1f), style = Type.small, color = Studio.colors.ink2,
            )
            Text(stringResource(R.string.percent, progress.percent), style = Type.small, color = Studio.colors.ink2)
        }
        ProgressLine(progress.percent / 100f)
    }
}

@Composable
private fun Finished(result: RunResult, on: QueueActions) {
    if (result.retryIds.isEmpty()) return Message(
        stringResource(R.string.queue_done_title), stringResource(R.string.queue_done_text),
        stringResource(R.string.open_library), on.library,
    )
    val reason = when (result.reason) {
        "rate_limit" -> R.string.ai_reason_rate_limit
        "quota" -> R.string.ai_reason_quota
        "auth" -> R.string.ai_reason_auth
        "invalid_response" -> R.string.ai_reason_response
        else -> R.string.ai_reason_offline
    }
    Message(
        stringResource(R.string.ai_partial_title),
        stringResource(reason) + " " + stringResource(R.string.ai_partial_text),
        stringResource(R.string.ai_retry), { on.retry(result.retryIds) },
        // С отклонённым ключом повтор не поможет, пока ключ не заменят.
        stringResource(if (result.reason == "auth") R.string.ai_check_key else R.string.open_library),
        if (result.reason == "auth") on.connect else on.library,
    )
}

@Composable
private fun QueueRow(item: QueueItem, output: String, idle: Boolean, onOpen: () -> Unit, onRemove: () -> Unit) {
    val active = item.status == "running"
    Row(
        Modifier.fillMaxWidth().pressable(enabled = idle, label = stringResource(R.string.language_title), onClick = onOpen).padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Cover(item.title, item.author, item.cover, 42.dp, 60.dp)
        Column(Modifier.weight(1f).padding(start = 14.dp, end = if (idle) 0.dp else 20.dp)) {
            Text(item.title, style = Type.item, maxLines = 2, overflow = TextOverflow.Ellipsis)
            val status = when {
                active -> stringResource(R.string.percent, item.percent)
                item.status == "pending" || item.status == "done" -> stringResource(R.string.queue_waiting)
                else -> item.statusLabel.replaceFirstChar { it.lowercase() }
            }
            val format = if (item.format.equals(output, ignoreCase = true)) output else "${item.format} → $output"
            val failed = item.status == "error" && item.stage.isNotEmpty()
            Text(
                when {
                    active && item.stage.isNotEmpty() -> "$status, ${item.stage}"
                    failed -> item.stage
                    else -> listOf(item.author, format, status).filter { it.isNotEmpty() }.joinToString(", ")
                },
                style = Type.small, color = if (failed) Studio.colors.delInk else Studio.colors.ink3,
                maxLines = if (failed) 3 else 1, overflow = TextOverflow.Ellipsis,
            )
            AnimatedVisibility(active) { ProgressLine(item.percent / 100f, Modifier.padding(top = 8.dp)) }
        }
        if (idle) IconAction(Icons.Close, stringResource(R.string.queue_remove), onRemove, Modifier.padding(end = 6.dp))
    }
}
