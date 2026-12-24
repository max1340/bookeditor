package io.github.max1340.fb2repair.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.AiState
import io.github.max1340.fb2repair.data.Host
import io.github.max1340.fb2repair.data.Tuning
import kotlinx.coroutines.launch

/** Числовая настройка: [auto] — значение, при котором решает движок. */
private class Dial(
    val title: Int, val text: Int, val options: List<Int>, val value: (Tuning) -> Int, val auto: Int = 0,
    val set: (Tuning, Int) -> Tuning,
)

private val Dials = listOf(
    Dial(R.string.tune_requests, R.string.tune_requests_text, listOf(0, 1, 2, 4, 8, 12, 16), { it.requests }) { t, v -> t.copy(requests = v) },
    Dial(R.string.tune_books, R.string.tune_books_text, listOf(0, 1, 2, 3), { it.books }) { t, v -> t.copy(books = v) },
    Dial(R.string.tune_batch, R.string.tune_batch_text, listOf(0, 20, 40, 60, 80, 110), { it.batch }) { t, v -> t.copy(batch = v) },
    Dial(R.string.tune_chars, R.string.tune_chars_text, listOf(0, 3000, 5000, 8000, 12000, 20000), { it.chars }) { t, v -> t.copy(chars = v) },
    Dial(R.string.tune_timeout, R.string.tune_timeout_text, listOf(60, 120, 180, 300, 600), { it.timeout }, auto = -1) { t, v -> t.copy(timeout = v) },
)

/** «Тонкая настройка»: как вычитывать и как обращаться к модели. */
@Composable
fun TuningScreen(
    ai: AiState,
    onTune: (Tuning) -> Unit,
    onRecheck: (Boolean) -> Unit,
    /** Кто предоставляет выбранную модель; null — список не получен. */
    loadHosts: suspend (quiet: Boolean) -> List<Host>?,
    onBack: () -> Unit,
) {
    val tuning = ai.tuning
    var dial by remember { mutableStateOf<Dial?>(null) }
    dial?.let { open ->
        val now = open.value(tuning)
        // Значение могли задать и не из списка: тогда оно тоже видно.
        val options = (open.options + now).distinct().sorted()
        ChoiceSheet(
            stringResource(open.title), options.map { Choice(it, open.name(it)) }, now, { onTune(open.set(tuning, it)) }, { dial = null },
            note = stringResource(open.text),
        )
    }
    Column(Modifier.fillMaxSize().background(Studio.colors.app).statusBarsPadding()) {
        BackHeader(stringResource(R.string.tune), onBack)
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(start = 20.dp, end = 20.dp, bottom = 40.dp)) {
            ToggleRow(R.string.tune_fast, R.string.tune_fast_text, tuning.fast) { onTune(tuning.copy(fast = it)) }
            Divider()
            ToggleRow(R.string.tune_arbiter, R.string.tune_arbiter_text, tuning.arbiter) { onTune(tuning.copy(arbiter = it)) }
            Divider()
            ToggleRow(R.string.set_recheck, R.string.set_recheck_text, ai.recheck, onRecheck)
            Group(R.string.tune_queries)
            Dials.forEachIndexed { i, item ->
                if (i > 0) Divider()
                LinkRow(stringResource(item.title), item.name(item.value(tuning))) { dial = item }
            }
            if (ai.active == "openrouter" && ai.ready) HostRows(ai, onTune, loadHosts)
        }
    }
}

@Composable
private fun HostRows(ai: AiState, onTune: (Tuning) -> Unit, load: suspend (quiet: Boolean) -> List<Host>?) {
    val tuning = ai.tuning
    val scope = rememberCoroutineScope()
    var hosts by remember(ai.model) { mutableStateOf<List<Host>?>(null) }
    var choosing by remember { mutableStateOf(false) }
    LaunchedEffect(ai.model) { hosts = load(true) }
    val found = hosts
    if (choosing && found != null) ChoiceSheet(
        stringResource(R.string.tune_host),
        listOf(Choice(Host.Auto, stringResource(R.string.tune_auto), stringResource(R.string.tune_host_auto))) +
            found.map { Choice(it, it.label, priceText(it.input, it.output)) },
        found.firstOrNull { it.tag == tuning.host } ?: Host.Auto,
        { onTune(tuning.copy(host = it.tag, hostName = it.name)) }, { choosing = false },
    )
    Group(R.string.tune_openrouter)
    LinkRow(stringResource(R.string.tune_host), tuning.hostName.ifEmpty { tuning.host }.ifEmpty { stringResource(R.string.tune_auto) }) {
        scope.launch {
            if (hosts == null) hosts = load(false)
            choosing = hosts != null
        }
    }
    Divider()
    ToggleRow(R.string.tune_fallback, R.string.tune_fallback_text, tuning.fallback) { onTune(tuning.copy(fallback = it)) }
}

@Composable
private fun Dial.name(value: Int) = when {
    value == auto -> stringResource(R.string.tune_auto)
    title == R.string.tune_timeout -> stringResource(R.string.tune_seconds, value)
    else -> value.toString()
}
