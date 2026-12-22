package io.github.max1340.fb2repair.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.max1340.fb2repair.R
import io.github.max1340.fb2repair.data.Decision
import io.github.max1340.fb2repair.data.Edit
import io.github.max1340.fb2repair.data.ReviewSession
import io.github.max1340.fb2repair.data.ReviewState
import kotlinx.coroutines.launch
import kotlin.math.abs

class ReviewActions(
    val close: () -> Unit,
    val toBook: () -> Unit,
    val begin: (ids: List<String>?) -> Unit,
    val step: (ids: List<String>, decision: Decision?) -> Unit,
    val undo: () -> Unit,
    val rewrite: (id: String) -> Unit,
    val save: () -> Unit,
    val retry: () -> Unit,
)

/** Чем закончился прошлый шаг: от этого зависит, куда уходит карточка. */
private enum class Move { Right, Left, Up, BackRight, BackLeft, BackUp }

/** Проверка по одной правке: вправо — принять, влево — отклонить. */
@Composable
fun ReviewScreen(title: String, state: ReviewState, on: ReviewActions) {
    val c = Studio.colors
    val loaded = !state.loading && state.error == null && state.book.isNotEmpty()
    var begun by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(loaded) {
        if (loaded && (!begun || state.session == null)) on.begin(null)
        if (loaded) begun = true
    }
    var move by remember { mutableStateOf(Move.Up) }
    val session = state.session ?: ReviewSession(emptyList())
    val edits = remember(state.edits) { state.edits.associateBy { it.id } }
    val current = session.current?.let { edits[it] }
    val step = { ids: List<String>, decision: Decision? ->
        move = when (decision) {
            Decision.Accepted -> Move.Right
            Decision.Rejected -> Move.Left
            else -> Move.Up
        }
        on.step(ids, decision)
    }
    val undo = {
        val last = session.log.lastOrNull()
        move = when {
            last?.manual.orEmpty().isNotEmpty() -> Move.BackUp
            last?.decision == Decision.Accepted -> Move.BackRight
            last?.decision == Decision.Rejected -> Move.BackLeft
            else -> Move.BackUp
        }
        on.undo()
    }
    val shown = when {
        state.error != null -> "error"
        !loaded || !begun || state.session == null -> "loading"
        else -> current?.id ?: "done"
    }

    Column(Modifier.fillMaxSize().background(c.app).statusBarsPadding().navigationBarsPadding()) {
        Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            IconAction(Icons.Close, stringResource(R.string.review_close), on.close)
            Text(title, Modifier.weight(1f), style = Type.heading, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (current != null) Text(
                stringResource(R.string.position, session.done + 1, session.ids.size),
                Modifier.padding(horizontal = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
                style = Type.tab, color = c.ink3,
            )
            val canUndo = session.log.isNotEmpty()
            val alpha by animateFloatAsState(if (canUndo) 1f else 0.3f, Motion.base(), label = "undo")
            IconAction(
                Icons.Undo, stringResource(R.string.review_undo), undo, Modifier.graphicsLayer { this.alpha = alpha }, enabled = canUndo,
            )
        }
        ProgressLine(if (session.ids.isEmpty()) 0f else session.done.toFloat() / session.ids.size, Modifier.padding(horizontal = 20.dp))

        AnimatedContent(
            shown, Modifier.weight(1f).fillMaxWidth(),
            transitionSpec = {
                // Новая карточка проявляется, когда прежняя уже ушла: тексты не накладываются.
                val appear = fadeIn(Motion.screenIn())
                val vanish = fadeOut(Motion.fast())
                when (move) {
                    Move.Right -> appear togetherWith slideOutHorizontally(Motion.base()) { it } + fadeOut(Motion.base())
                    Move.Left -> appear togetherWith slideOutHorizontally(Motion.base()) { -it } + fadeOut(Motion.base())
                    Move.Up -> appear togetherWith slideOutVertically(Motion.base()) { -it / 10 } + vanish
                    Move.BackRight -> slideInHorizontally(Motion.slow()) { it } + fadeIn(Motion.slow()) togetherWith vanish
                    Move.BackLeft -> slideInHorizontally(Motion.slow()) { -it } + fadeIn(Motion.slow()) togetherWith vanish
                    Move.BackUp -> slideInVertically(Motion.slow()) { -it / 10 } + appear togetherWith vanish
                } using SizeTransform(clip = false)
            },
            label = "card",
        ) { id ->
            when (id) {
                "error" -> Message(
                    state.error.orEmpty().ifEmpty { stringResource(R.string.action_failed) }, "",
                    stringResource(R.string.retry), on.retry,
                )
                "loading" -> LoadingEdits()
                "done" -> Done(session, on)
                else -> edits[id]?.let { edit -> Card(edit, active = id == shown) { step(listOf(id), it) } }
            }
        }

        AnimatedVisibility(
            current != null,
            enter = expandVertically(Motion.base()) + fadeIn(Motion.base()),
            exit = shrinkVertically(Motion.base()) + fadeOut(Motion.fast()),
        ) {
            val similar = current?.let { e -> session.left().filter { edits[it]?.group == e.group } }.orEmpty()
            val decide = { decision: Decision? -> if (current != null) step(listOf(current.id), decision) }
            Column(Modifier.padding(start = 20.dp, end = 20.dp, top = 12.dp, bottom = 4.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    StudioButton(stringResource(R.string.reject), { decide(Decision.Rejected) }, Modifier.weight(1f))
                    StudioButton(stringResource(R.string.accept), { decide(Decision.Accepted) }, Modifier.weight(1f), primary = true)
                }
                FlowRow(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
                    TextAction(stringResource(R.string.skip)) { decide(null) }
                    TextAction(stringResource(R.string.review_rewrite)) {
                        move = Move.Up
                        current?.let { on.rewrite(it.id) }
                    }
                    AnimatedVisibility(similar.size > 1, enter = fadeIn(Motion.base()), exit = fadeOut(Motion.fast())) {
                        TextAction(stringResource(R.string.accept_similar, similar.size)) { step(similar, Decision.Accepted) }
                    }
                }
            }
        }
    }
}

@Composable
private fun Card(edit: Edit, active: Boolean, onDecide: (Decision) -> Unit) {
    val c = Studio.colors
    val scope = rememberCoroutineScope()
    val haptic = LocalHapticFeedback.current
    val x = remember { Animatable(0f) }
    // Отмена может вернуть карточку, которая ещё не успела уйти с экрана.
    LaunchedEffect(active) { if (active) x.animateTo(0f, Motion.base()) }
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val width = constraints.maxWidth.toFloat()
        val limit = width * 0.28f
        val fling = with(LocalDensity.current) { 900.dp.toPx() }
        val armed by remember(limit) { derivedStateOf { abs(x.value) > limit } }
        LaunchedEffect(armed) { if (armed) haptic.performHapticFeedback(HapticFeedbackType.GestureThresholdActivate) }

        // Подпись открывается на месте, которое освобождает карточка.
        for ((sign, label, side) in listOf(
            Triple(1, R.string.accept, Alignment.CenterStart), Triple(-1, R.string.reject, Alignment.CenterEnd),
        )) Text(
            stringResource(label),
            Modifier.align(side).padding(horizontal = 20.dp).clearAndSetSemantics { }
                .graphicsLayer { alpha = (x.value * sign / limit).coerceIn(0f, 1f) },
            style = Type.item, color = c.ink,
        )
        Column(
            Modifier.fillMaxSize()
                .draggable(
                    rememberDraggableState { delta -> scope.launch { x.snapTo(x.value + delta) } },
                    Orientation.Horizontal, enabled = active,
                    onDragStopped = { velocity ->
                        val far = abs(x.value) > limit || abs(velocity) > fling && velocity * x.value > 0
                        if (far) onDecide(if (x.value > 0) Decision.Accepted else Decision.Rejected)
                        else x.animateTo(0f, Motion.base())
                    },
                )
                .graphicsLayer {
                    translationX = x.value
                    alpha = 1f - (abs(x.value) / width).coerceIn(0f, 1f) * 0.6f
                }
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight).padding(horizontal = 20.dp, vertical = 16.dp),
            verticalArrangement = Arrangement.spacedBy(18.dp, Alignment.CenterVertically),
        ) {
            if (edit.chapter.isNotEmpty()) Text(edit.chapter, style = Type.small, color = c.ink3)
            if (edit.lead.isNotEmpty()) Text(edit.lead, style = Type.tab, color = c.ink3)
            DiffBlock(edit, Type.body.copy(fontSize = 19.sp, lineHeight = 28.sp))
            if (edit.next.isNotEmpty()) Text(edit.next, style = Type.tab, color = c.ink3)
        }
    }
}

@Composable
private fun Done(session: ReviewSession, on: ReviewActions) {
    val skipped = session.skipped
    val text = buildList {
        add(stringResource(R.string.review_accepted, session.count(Decision.Accepted)))
        add(stringResource(R.string.review_rejected, session.count(Decision.Rejected)))
        if (session.rewritten > 0) add(stringResource(R.string.review_rewritten, session.rewritten))
        if (skipped.isNotEmpty()) add(stringResource(R.string.review_skipped, skipped.size))
    }.joinToString(" ")
    when {
        session.ids.isEmpty() -> Message(
            stringResource(R.string.edits_no_disputed), "", stringResource(R.string.review_to_book), on.toBook,
        )
        skipped.isEmpty() -> Message(
            stringResource(R.string.review_done), text,
            stringResource(R.string.save_book), on.save, stringResource(R.string.review_to_book), on.toBook,
        )
        else -> Message(
            stringResource(R.string.review_almost), text,
            stringResource(R.string.review_to_skipped), { on.begin(skipped) }, stringResource(R.string.review_to_book), on.toBook,
        )
    }
}
