package io.github.max1340.fb2repair.ui

import io.github.max1340.fb2repair.data.AiModel
import io.github.max1340.fb2repair.data.AiState
import io.github.max1340.fb2repair.data.Provider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AiLogicTest {

    private val models = listOf(
        AiModel("deepseek/deepseek-chat", "DeepSeek V3", 0.2, 0.8),
        AiModel("qwen/qwen-plus", "Qwen Plus", 0.4, 1.2),
        AiModel("qwen/qwen-turbo", "Qwen Turbo", 0.05, 0.2),
    )

    @Test
    fun `prices keep the digits that matter`() {
        assertEquals(
            listOf("$0", "$12", "$1.25", "$0.5", "$0.25", "$0.05", "$0.0042", "$0.00012"),
            listOf(0.0, 12.0, 1.25, 0.5, 0.25, 0.05, 0.0042, 0.00012).map(::usd),
        )
    }

    @Test
    fun `models are found by any words of name and id`() {
        assertEquals(listOf("qwen/qwen-turbo"), findModels(models, "TURBO qwen", "").map { it.id })
        assertTrue(findModels(models, "gpt", "").isEmpty())
    }

    @Test
    fun `selected model comes first until a search`() {
        assertEquals("qwen/qwen-plus", findModels(models, "", "qwen/qwen-plus").first().id)
        assertEquals(3, findModels(models, " ", "qwen/qwen-plus").size)
    }

    @Test
    fun `ai is ready only with a key, models and a chosen model`() {
        fun state(hasKey: Boolean, model: String, list: List<AiModel> = models) =
            AiState(listOf(Provider("openrouter", "OpenRouter", true, hasKey, "", model)), "openrouter", list)
        assertTrue(state(true, "qwen/qwen-plus").ready)
        assertFalse(state(false, "qwen/qwen-plus").connected)
        assertFalse(state(true, "").ready)
        assertFalse(state(true, "qwen/qwen-plus", emptyList()).connected)
        assertFalse(AiState().ready)
    }
}
