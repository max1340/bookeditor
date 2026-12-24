package io.github.max1340.fb2repair.data

import androidx.compose.runtime.Immutable
import org.json.JSONObject

/** Сценарии те же, что на ПК (applyPreset в main.js). */
enum class Scenario {
    Fast, Full, NoAi;

    val usesAi get() = this != NoAi

    fun options(itemIds: List<String>): JSONObject = JSONObject()
        .put("item_ids", org.json.JSONArray(itemIds))
        .put("checkpoint_action", "resume")
        .put("use_ai", usesAi)
        .put("ai_metadata", usesAi)
        .put("ai_headings", usesAi)
        .put("ai_ocr", this == Full)
        .put("ai_proofread", usesAi)
        .put("proofread_mode", mode)

    /** То, что запоминается до следующего запуска приложения. */
    fun settings(): JSONObject = JSONObject().put("use_ai", usesAi).apply { if (usesAi) put("proofread_mode", mode) }

    private val mode get() = if (this == Full) "full" else "smart"

    companion object {
        fun from(settings: JSONObject) = when {
            !settings.optBoolean("use_ai", true) -> NoAi
            settings.text("proofread_mode") == "full" -> Full
            else -> Fast
        }
    }
}

@Immutable
data class Provider(
    val id: String,
    val label: String,
    val needsKey: Boolean,
    val hasKey: Boolean,
    val url: String,
    val model: String,
)

@Immutable
data class AiModel(val id: String, val name: String, val input: Double?, val output: Double?) {
    companion object {
        fun from(o: JSONObject) = AiModel(
            o.text("id"), o.text("name").ifEmpty { o.text("id") }, o.number("input_per_1m"), o.number("output_per_1m"),
        )
    }
}

/** Тонкая настройка вычитки и запросов. Ноль — решает движок. */
@Immutable
data class Tuning(
    /** Без долгих рассуждений модели. */
    val fast: Boolean = true,
    /** Часть спорных правок модель решает сама. */
    val arbiter: Boolean = true,
    val requests: Int = 0,
    val books: Int = 0,
    val batch: Int = 0,
    val chars: Int = 0,
    val timeout: Int = 120,
    /** Кто предоставляет модель OpenRouter; пусто — выбирает OpenRouter. */
    val host: String = "",
    val hostName: String = "",
    val fallback: Boolean = false,
) {
    fun json(): JSONObject = JSONObject()
        .put("fast_no_think", fast).put("ai_arbiter_enabled", arbiter)
        .put("ai_concurrency", requests).put("max_parallel_books", books)
        .put("batch_size", batch).put("batch_char_budget", chars).put("timeout", timeout)
        .put("openrouter_provider", host).put("openrouter_provider_name", hostName).put("openrouter_allow_fallbacks", fallback)

    companion object {
        fun from(o: JSONObject) = Tuning(
            o.optBoolean("fast_no_think", true), o.optBoolean("ai_arbiter_enabled", true),
            o.optInt("ai_concurrency"), o.optInt("max_parallel_books"),
            o.optInt("batch_size"), o.optInt("batch_char_budget"), o.optInt("timeout", 120),
            o.text("openrouter_provider"), o.text("openrouter_provider_name"), o.optBoolean("openrouter_allow_fallbacks"),
        )
    }
}

/** Поставщик модели OpenRouter: у каждого своя цена. */
@Immutable
data class Host(val tag: String, val name: String, val precision: String, val input: Double?, val output: Double?) {
    /** Один поставщик может держать модель в разной точности. */
    val label get() = if (precision.isEmpty()) name else "$name, $precision"

    companion object {
        val Auto = Host("", "", "", null, null)

        fun from(o: JSONObject): Host {
            val price = o.optJSONObject("pricing") ?: JSONObject()
            return Host(
                o.text("tag"), o.text("provider_name"), o.text("quantization").takeIf { it != "unknown" }.orEmpty(), price.number("prompt_per_1m"), price.number("completion_per_1m"),
            )
        }
    }
}

/** Подключение и выбор модели. */
@Immutable
data class AiState(
    val providers: List<Provider> = emptyList(),
    val active: String = "",
    val models: List<AiModel> = emptyList(),
    val scenario: Scenario = Scenario.NoAi,
    val webLookup: Boolean = true,
    val auditOnAdd: Boolean = true,
    val recheck: Boolean = true,
    /** Явно одинаковых авторов движок объединяет сам. */
    val autoMerge: Boolean = false,
    val tuning: Tuning = Tuning(),
) {
    val provider get() = providers.firstOrNull { it.id == active }
    val model get() = provider?.model.orEmpty()
    val modelName get() = models.firstOrNull { it.id == model }?.name ?: model

    /** Список моделей приходит только при удачном подключении. */
    val connected get() = provider.let { it != null && (it.hasKey || !it.needsKey) && models.isNotEmpty() }
    val ready get() = connected && model.isNotEmpty()

    companion object {
        fun from(state: JSONObject): AiState {
            val settings = state.optJSONObject("settings") ?: JSONObject()
            val saved = settings.optJSONObject("providers") ?: JSONObject()
            return AiState(
                providers = state.optJSONArray("provider_defs").mapObjects { def ->
                    val own = saved.optJSONObject(def.text("id")) ?: JSONObject()
                    Provider(
                        def.text("id"), def.text("label"), def.optBoolean("requires_key"), own.optBoolean("has_key"),
                        own.text("base_url"), own.text("model"),
                    )
                },
                active = settings.text("active_provider"),
                models = state.optJSONArray("models_meta").mapObjects(AiModel::from),
                scenario = Scenario.from(settings),
                webLookup = settings.optBoolean("metadata_web_lookup", true),
                auditOnAdd = settings.optBoolean("auto_audit_queue_metadata", true),
                recheck = settings.optBoolean("verify_review_edits", true),
                autoMerge = settings.optBoolean("auto_normalize_authors"),
                tuning = Tuning.from(settings),
            )
        }
    }
}

/** Смета запуска. [low] и [high] пусты, если тариф модели неизвестен. */
@Immutable
data class Estimate(val free: Boolean, val low: Double?, val high: Double?, val warning: String) {
    companion object {
        fun from(o: JSONObject): Estimate? {
            if (!o.optBoolean("ok") || !o.optBoolean("ai") || o.optInt("books_to_process") == 0) return null
            val rate = o.optJSONObject("pricing")
            val known = rate?.number("input_per_1m") != null && rate.number("output_per_1m") != null
            return Estimate(
                free = o.optBoolean("free"),
                low = if (known) o.number("cost_low") else null,
                high = if (known) o.number("cost_high") else null,
                warning = o.text("warning"),
            )
        }
    }
}

/** Общий ход запуска. */
@Immutable
data class RunProgress(val percent: Int = 0, val eta: String = "", val waiting: Boolean = false)

/** Чем закончился запуск: [retryIds] — книги, которые ИИ вычитал не до конца. */
@Immutable
data class RunResult(val retryIds: List<String> = emptyList(), val reason: String = "", val stopped: Boolean = false) {
    companion object {
        fun from(e: JSONObject): RunResult {
            val ids = e.optJSONArray("retry_ai_ids")
            return RunResult(
                retryIds = if (ids == null) emptyList() else List(ids.length()) { ids.getString(it) },
                reason = e.optJSONObject("ai_outcome")?.text("reason").orEmpty(),
                stopped = e.optBoolean("stopped"),
            )
        }
    }
}

fun JSONObject.number(key: String): Double? = if (isNull(key)) null else optDouble(key).takeIf { !it.isNaN() }
