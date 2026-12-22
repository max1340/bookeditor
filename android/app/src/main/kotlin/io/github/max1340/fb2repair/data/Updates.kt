package io.github.max1340.fb2repair.data

import android.content.Context
import android.util.Log
import androidx.compose.runtime.Immutable
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

const val REPO_PAGE = "https://github.com/max1340/bookeditor"
private const val API = "https://api.github.com/repos/max1340/bookeditor"
private const val TAG_PREFIX = "android-v"

fun releasePage(version: String) = "$REPO_PAGE/releases/tag/$TAG_PREFIX$version"

enum class UpdatePhase { Idle, Checking, None, CheckFailed, Found, Loading, LoadFailed, Ready }

@Immutable
data class UpdateState(
    val phase: UpdatePhase = UpdatePhase.Idle,
    /** Версия, до которой можно обновиться. */
    val version: String = "",
    val size: Long = 0,
    val percent: Int = 0,
    /** Скачанный и проверенный файл. */
    val file: File? = null,
)

/**
 * Обновление приложения с GitHub. Проверяем и скачиваем только по касанию: само приложение туда не ходит.
 * Устанавливает файл система, она же сверяет подпись с установленной версией.
 */
class Updater(context: Context) {

    val current: String = context.packageManager.getPackageInfo(context.packageName, 0).versionName.orEmpty()
    val state = MutableStateFlow(UpdateState())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val folder = File(context.cacheDir, "updates")
    private var job: Job? = null

    init {
        // После обновления скачанный файл больше не нужен.
        scope.launch(Dispatchers.IO) { clean { version -> order(version) > order(current) } }
    }

    fun check() = run(UpdatePhase.CheckFailed) {
        state.value = UpdateState(UpdatePhase.Checking)
        val refs = JSONArray(read("$API/git/matching-refs/tags/$TAG_PREFIX"))
        val version = newerVersion(List(refs.length()) { refs.getJSONObject(it).getString("ref") }, current)
        state.value = if (version == null) UpdateState(UpdatePhase.None) else {
            val assets = JSONObject(read("$API/releases/tags/$TAG_PREFIX$version")).getJSONArray("assets")
            val apk = List(assets.length()) { assets.getJSONObject(it) }.firstOrNull { it.text("name") == fileName(version) }
                ?: throw IOException("no apk in $version")
            UpdateState(UpdatePhase.Found, version, apk.optLong("size"))
        }
    }

    fun download() {
        val version = state.value.version
        if (version.isEmpty()) return
        run(UpdatePhase.LoadFailed) {
            state.update { it.copy(phase = UpdatePhase.Loading, percent = 0) }
            val name = fileName(version)
            val page = "$REPO_PAGE/releases/download/$TAG_PREFIX$version"
            val expected = checksum(read("$page/sha256sums.txt"), name) ?: throw IOException("no checksum for $name")
            val file = File(folder, name)
            withContext(Dispatchers.IO) {
                clean { it == version }
                // Файл мог остаться с прошлого раза, когда установку отложили.
                if (!file.exists() || sha256(file) != expected) fetch("$page/$name", file, expected)
            }
            state.update { it.copy(phase = UpdatePhase.Ready, percent = 100, file = file) }
        }
    }

    fun cancel() {
        job?.cancel()
        state.update { if (it.phase == UpdatePhase.Loading) it.copy(phase = UpdatePhase.Found, percent = 0) else it }
    }

    private fun run(failure: UpdatePhase, block: suspend () -> Unit) {
        if (job?.isActive == true) return
        job = scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: IOException) {
                Log.w("Updates", "failed", e)
                state.update { it.copy(phase = failure) }
            } catch (e: JSONException) {
                Log.w("Updates", "unexpected answer", e)
                state.update { it.copy(phase = failure) }
            }
        }
    }

    private suspend fun fetch(url: String, target: File, expected: String) = withContext(Dispatchers.IO) {
        folder.mkdirs()
        val part = File(folder, "${target.name}.part")
        try {
            val digest = MessageDigest.getInstance("SHA-256")
            val total = state.value.size
            var done = 0L
            open(url) { link ->
                part.outputStream().use { out ->
                    link.inputStream.use { input ->
                        val buffer = ByteArray(64 * 1024)
                        while (true) {
                            ensureActive()
                            val n = input.read(buffer)
                            if (n < 0) break
                            out.write(buffer, 0, n)
                            digest.update(buffer, 0, n)
                            done += n
                            val percent = if (total > 0) (done * 100 / total).toInt().coerceAtMost(100) else 0
                            if (percent != state.value.percent) ensureActive().also { state.update { it.copy(percent = percent) } }
                        }
                    }
                }
            }
            if (digest.digest().hex() != expected) throw IOException("checksum mismatch")
            if (!part.renameTo(target)) throw IOException("rename failed")
        } finally {
            part.delete()
        }
    }

    private suspend fun read(url: String): String = withContext(Dispatchers.IO) {
        open(url) { link -> link.inputStream.bufferedReader().use { it.readText() } }
    }

    private inline fun <T> open(url: String, block: (HttpURLConnection) -> T): T {
        val link = URL(url).openConnection() as HttpURLConnection
        try {
            link.connectTimeout = 10_000
            link.readTimeout = 20_000
            // Без этого Android отправит модель телефона и номер сборки.
            link.setRequestProperty("User-Agent", "fb2-repair-android")
            return block(link)
        } finally {
            link.disconnect()
        }
    }

    /** Удаляет скачанное, кроме версий, для которых [keep] вернул true. */
    private fun clean(keep: (String) -> Boolean) = folder.listFiles().orEmpty().forEach { file ->
        val version = file.name.removeSuffix(".apk").substringAfterLast("-v", "")
        if (!file.name.endsWith(".apk") || !keep(version)) file.delete()
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        return digest.digest().hex()
    }

    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }
}

private fun fileName(version: String) = "FB2-Repair-Studio-Android-v$version.apk"

/** Сумма файла [name] из списка в формате sha256sum. */
internal fun checksum(sums: String, name: String): String? = sums.lines()
    .map { it.trim().split(Regex("\\s+\\*?"), limit = 2) }
    .firstOrNull { it.size == 2 && it[1] == name && Regex("[0-9a-fA-F]{64}").matches(it[0]) }
    ?.first()?.lowercase()

/**
 * Самая новая версия из тегов `android-vX.Y.Z`, если она новее [current].
 * Смотрим теги, а не «последний релиз»: последним на GitHub числится релиз для Windows.
 */
internal fun newerVersion(refs: List<String>, current: String): String? = refs
    .map { it.substringAfterLast(TAG_PREFIX, "") }
    .filter { Regex("""\d+\.\d+\.\d+""").matches(it) }
    .maxByOrNull(::order)
    ?.takeIf { order(it) > order(current) }

private fun order(version: String): Long =
    version.split('.').fold(0L) { sum, part -> sum * 100_000 + (part.toLongOrNull() ?: 0) }
