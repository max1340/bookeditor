package io.github.max1340.fb2repair

import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.view.KeyEvent
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.core.content.FileProvider
import androidx.core.content.IntentCompat
import androidx.core.graphics.drawable.toDrawable
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.max1340.fb2repair.data.LibraryModel
import io.github.max1340.fb2repair.data.ThemeChoice
import io.github.max1340.fb2repair.ui.StudioApp
import io.github.max1340.fb2repair.ui.StudioTheme
import java.io.File

class MainActivity : ComponentActivity() {

    private val model: LibraryModel get() = (application as App).library

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val prefs = (application as App).prefs
        setContent {
            val theme by prefs.theme.collectAsStateWithLifecycle()
            val dark = when (theme) {
                ThemeChoice.Light -> false
                ThemeChoice.Dark -> true
                ThemeChoice.System -> isSystemInDarkTheme()
            }
            DisposableEffect(dark) {
                paintWindow(dark)
                onDispose { }
            }
            StudioTheme(dark) { StudioApp(model, prefs, (application as App).updater, ::share, ::install) }
        }
        model.setLanguage(getString(R.string.engine_lang))
        // При повороте экрана система присылает тот же Intent ещё раз.
        if (savedInstanceState == null) receive(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        receive(intent)
    }

    override fun onStart() {
        super.onStart()
        model.setForeground(true)
        RepairService.clearResult(this)
    }

    override fun onStop() {
        model.setForeground(false)
        super.onStop()
    }

    /** Во время чтения кнопки громкости листают страницы. */
    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        val turn = pageTurn(keyCode) ?: return super.onKeyDown(keyCode, event)
        turn(keyCode == KeyEvent.KEYCODE_VOLUME_DOWN)
        return true
    }

    // Отпускание тоже оставляем себе: иначе система покажет ползунок громкости.
    override fun onKeyUp(keyCode: Int, event: KeyEvent?): Boolean = pageTurn(keyCode) != null || super.onKeyUp(keyCode, event)

    private fun pageTurn(keyCode: Int) =
        model.reader.onVolumeKey.takeIf { keyCode == KeyEvent.KEYCODE_VOLUME_DOWN || keyCode == KeyEvent.KEYCODE_VOLUME_UP }

    /** Книги, присланные через «Поделиться» и «Открыть с помощью». */
    private fun receive(intent: Intent) {
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) return
        val uris = when (intent.action) {
            Intent.ACTION_VIEW -> listOfNotNull(intent.data)
            Intent.ACTION_SEND ->
                listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
            Intent.ACTION_SEND_MULTIPLE ->
                IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
            else -> emptyList()
        }
        model.import(uris)
    }

    /** Значки в строке состояния и фон окна должны подходить к выбранной теме, а не к системной. */
    private fun paintWindow(dark: Boolean) {
        val bars = SystemBarStyle.auto(Color.TRANSPARENT, Color.TRANSPARENT) { dark }
        enableEdgeToEdge(bars, bars)
        window.setBackgroundDrawable((if (dark) 0xFF121315 else 0xFFF8F8F9).toInt().toDrawable())
    }

    private fun share(file: File) {
        val uri = FileProvider.getUriForFile(this, "$packageName.files", file)
        val send = Intent(Intent.ACTION_SEND)
            .setType(
                when (file.extension) {
                    "epub" -> "application/epub+zip"
                    "txt" -> "text/plain"
                    else -> "application/octet-stream"
                }
            )
            .putExtra(Intent.EXTRA_STREAM, uri)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        send.clipData = ClipData.newRawUri(file.name, uri)
        // Отправлять файл самим себе незачем.
        val chooser = Intent.createChooser(send, null)
            .putExtra(Intent.EXTRA_EXCLUDE_COMPONENTS, arrayOf(componentName))
        startActivity(chooser)
    }

    /** Открывает системную установку: разрешение и подтверждение спрашивает Android. */
    private fun install(apk: File) {
        val view = Intent(Intent.ACTION_VIEW)
            .setDataAndType(FileProvider.getUriForFile(this, "$packageName.files", apk), "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        try {
            startActivity(view)
        } catch (e: ActivityNotFoundException) {
            Log.w("Updates", "no installer", e)
        }
    }
}
