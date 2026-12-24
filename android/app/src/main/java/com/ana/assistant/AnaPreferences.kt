package com.ana.assistant

import android.content.Context
import android.content.SharedPreferences

/**
 * App-private persistent preferences for Ana's local features, thresholds,
 * and overlay positioning.
 */
class AnaPreferences(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("ana_prefs", Context.MODE_PRIVATE)

    var heyAnaEnabled: Boolean
        get() = prefs.getBoolean("hey_ana_enabled", false)
        set(value) = prefs.edit().putBoolean("hey_ana_enabled", value).apply()

    var doubleClapEnabled: Boolean
        get() = prefs.getBoolean("double_clap_enabled", false)
        set(value) = prefs.edit().putBoolean("double_clap_enabled", value).apply()

    var floatingOrbEnabled: Boolean
        get() = prefs.getBoolean("floating_orb_enabled", false)
        set(value) = prefs.edit().putBoolean("floating_orb_enabled", value).apply()

    var clapIntervalMinMs: Long
        get() = prefs.getLong("clap_interval_min_ms", 150L)
        set(value) = prefs.edit().putLong("clap_interval_min_ms", value.coerceIn(80L, 500L)).apply()

    var clapIntervalMaxMs: Long
        get() = prefs.getLong("clap_interval_max_ms", 900L)
        set(value) = prefs.edit().putLong("clap_interval_max_ms", value.coerceIn(350L, 1800L)).apply()

    var clapSensitivity: Float
        get() = prefs.getFloat("clap_sensitivity", 0.55f)
        set(value) = prefs.edit().putFloat("clap_sensitivity", value.coerceIn(0.1f, 1.0f)).apply()

    var voiceVerificationEnabled: Boolean
        get() = prefs.getBoolean("voice_verify_enabled", false)
        set(value) = prefs.edit().putBoolean("voice_verify_enabled", value).apply()

    var voiceVerifyThreshold: Float
        get() = prefs.getFloat("voice_verify_threshold", 0.72f)
        set(value) = prefs.edit().putFloat("voice_verify_threshold", value.coerceIn(0.50f, 0.95f)).apply()

    var wakeCooldownMs: Long
        get() = prefs.getLong("wake_cooldown_ms", 2500L)
        set(value) = prefs.edit().putLong("wake_cooldown_ms", value.coerceIn(1000L, 8000L)).apply()

    var captureSilenceMs: Long
        get() = prefs.getLong("capture_silence_ms", 1000L)
        set(value) = prefs.edit().putLong("capture_silence_ms", value.coerceIn(500L, 2500L)).apply()

    var captureMaxDurationMs: Long
        get() = prefs.getLong("capture_max_duration_ms", 15000L)
        set(value) = prefs.edit().putLong("capture_max_duration_ms", value.coerceIn(5000L, 60000L)).apply()

    var orbX: Int
        get() = prefs.getInt("orb_x", 40)
        set(value) = prefs.edit().putInt("orb_x", value).apply()

    var orbY: Int
        get() = prefs.getInt("orb_y", 260)
        set(value) = prefs.edit().putInt("orb_y", value).apply()

    var lanSyncEnabled: Boolean
        get() = prefs.getBoolean("lan_sync_enabled", false)
        set(value) = prefs.edit().putBoolean("lan_sync_enabled", value).apply()

    var lanPeerHost: String
        get() = prefs.getString("lan_peer_host", "") ?: ""
        set(value) = prefs.edit().putString("lan_peer_host", value.trim()).apply()

    var lanPeerPort: Int
        get() = prefs.getInt("lan_peer_port", 48251)
        set(value) = prefs.edit().putInt("lan_peer_port", value.coerceIn(1024, 65535)).apply()

    var lanPairingToken: String
        get() = prefs.getString("lan_pairing_token", "") ?: ""
        set(value) = prefs.edit().putString("lan_pairing_token", value.trim()).apply()
}
