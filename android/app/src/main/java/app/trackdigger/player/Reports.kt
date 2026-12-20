package app.trackdigger.player

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.net.HttpURLConnection
import java.net.URL
import java.time.OffsetDateTime
import java.util.UUID

@Serializable
data class Report(
    val id: String = UUID.randomUUID().toString(),
    val text: String,
    val at: String = OffsetDateTime.now().toString(),
    val context: Map<String, String> = emptyMap(),
    /** "report" (a problem) or "review" (send this song back to Review on the computer). */
    val kind: String = "report",
    val song: String? = null,
)

@Serializable
private data class Pending(val reports: List<Report> = emptyList())

/**
 * "Report a problem". Reports wait on the phone until TrackDigger on the computer can take
 * them (through the same Tailscale link as the Claude connector); there they show up on the
 * Phone page, and Claude can read them with the phone_reports tool.
 */
class Reports(private val context: Context) {
    private val prefs = context.getSharedPreferences("reports", Context.MODE_PRIVATE)
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    fun pending(): List<Report> = try {
        json.decodeFromString(Pending.serializer(), prefs.getString("pending", null) ?: "{}").reports
    } catch (e: Exception) {
        emptyList()
    }

    private fun keep(list: List<Report>) =
        prefs.edit().putString("pending", json.encodeToString(Pending.serializer(), Pending(list))).apply()

    fun add(report: Report) = synchronized(this) { keep(pending() + report) }

    /** Sends what is waiting. Returns how many are still waiting. */
    suspend fun flush(url: String?): Int = withContext(Dispatchers.IO) {
        val waiting = synchronized(this@Reports) { pending() }
        if (url == null || waiting.isEmpty()) return@withContext waiting.size
        val sent = waiting.filter { send(url, it) }.map { it.id }.toSet()
        synchronized(this@Reports) { keep(pending().filterNot { it.id in sent }) }
        waiting.size - sent.size
    }

    private fun send(url: String, r: Report): Boolean = try {
        val c = URL(url).openConnection() as HttpURLConnection
        c.requestMethod = "POST"
        c.connectTimeout = 8000
        c.readTimeout = 8000
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json")
        c.outputStream.use { it.write(json.encodeToString(Report.serializer(), r).toByteArray()) }
        val ok = c.responseCode in 200..299
        c.disconnect()
        ok
    } catch (e: Exception) {
        false
    }
}
