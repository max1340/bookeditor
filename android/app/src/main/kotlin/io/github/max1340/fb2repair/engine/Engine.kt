package io.github.max1340.fb2repair.engine

import android.content.Context
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import io.github.max1340.fb2repair.R
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** Доступ к Python-движку через mobile_bridge.py. Все вызовы уходят с главного потока. */
class Engine(private val context: Context) {

    private val bridge: PyObject by lazy {
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        Python.getInstance().getModule("mobile_bridge")
    }

    /** Поднимает движок и возвращает начальное состояние. Повторный вызов безопасен. */
    suspend fun start(): JSONObject = withContext(Dispatchers.IO) {
        JSONObject(
            bridge.callAttr("start", context.filesDir.path, context.getString(R.string.engine_lang), KeyVault(context)).toString()
        )
    }

    suspend fun get(path: String): JSONObject = call("GET", path, null)

    suspend fun post(path: String, body: JSONObject = JSONObject()): JSONObject =
        call("POST", path, body)

    private suspend fun call(method: String, path: String, body: JSONObject?): JSONObject =
        withContext(Dispatchers.IO) {
            JSONObject(bridge.callAttr("call", method, path, body?.toString() ?: "").toString())
        }

    /** Ждёт события движка не дольше [seconds]; пустой список — событий не было. */
    suspend fun waitEvents(seconds: Double): List<JSONObject> = withContext(Dispatchers.IO) {
        val events = JSONArray(bridge.callAttr("wait_events", seconds).toString())
        List(events.length()) { events.getJSONObject(it) }
    }

    suspend fun setForeground(value: Boolean) = withContext(Dispatchers.IO) {
        bridge.callAttr("set_foreground", value)
        if (!value) bridge.callAttr("flush")
        Unit
    }
}
