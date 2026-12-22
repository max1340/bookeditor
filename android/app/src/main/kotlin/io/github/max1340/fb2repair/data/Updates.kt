package io.github.max1340.fb2repair.data

import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONException
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

const val REPO_PAGE = "https://github.com/max1340/bookeditor"
private const val TAG_PREFIX = "android-v"

fun releasePage(version: String) = "$REPO_PAGE/releases/tag/$TAG_PREFIX$version"

/**
 * Новая версия на GitHub; пустая строка — установлена последняя, null — проверить не удалось.
 * Смотрим теги, а не «последний релиз»: последним на GitHub числится релиз для Windows.
 */
suspend fun checkUpdate(current: String): String? = withContext(Dispatchers.IO) {
    val url = URL("https://api.github.com/repos/max1340/bookeditor/git/matching-refs/tags/$TAG_PREFIX")
    val link = url.openConnection() as HttpURLConnection
    try {
        link.connectTimeout = 10_000
        link.readTimeout = 10_000
        // Без этого Android отправит модель телефона и номер сборки.
        link.setRequestProperty("User-Agent", "fb2-repair-android")
        val refs = JSONArray(link.inputStream.bufferedReader().use { it.readText() })
        newerVersion(List(refs.length()) { refs.getJSONObject(it).getString("ref") }, current).orEmpty()
    } catch (e: IOException) {
        Log.w("Updates", "check failed", e)
        null
    } catch (e: JSONException) {
        Log.w("Updates", "unexpected answer", e)
        null
    } finally {
        link.disconnect()
    }
}

/** Самая новая версия из тегов `android-vX.Y.Z`, если она новее [current]. */
internal fun newerVersion(refs: List<String>, current: String): String? = refs
    .map { it.substringAfterLast(TAG_PREFIX, "") }
    .filter { Regex("""\d+\.\d+\.\d+""").matches(it) }
    .maxByOrNull(::order)
    ?.takeIf { order(it) > order(current) }

private fun order(version: String): Long =
    version.split('.').fold(0L) { sum, part -> sum * 100_000 + (part.toLongOrNull() ?: 0) }