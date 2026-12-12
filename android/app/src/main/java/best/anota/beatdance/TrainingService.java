package best.anota.beatdance;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.net.wifi.WifiManager;
import android.os.IBinder;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import com.chaquo.python.Python;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

public final class TrainingService extends Service {
    private static final int RATE = 44100;
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private final List<AudioTrack> playing = new ArrayList<>();
    private final Set<Integer> scheduled = new HashSet<>();
    private PowerManager.WakeLock wakeLock;
    private WifiManager.MulticastLock multicast;
    private volatile String client = "";
    private static volatile boolean muted;
    private static volatile float volume = .85f;
    private String take = "";
    private int cursor;
    private boolean started;

    @Override public IBinder onBind(Intent intent) { return null; }

    static void setControls(boolean silent, float level) {
        muted = silent;
        volume = level;
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel("training", "运动采集", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, StudioActivity.class)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        startForeground(1, new Notification.Builder(this, "training").setContentTitle("BeatDance 正在训练")
            .setContentText("正在接收腕带数据。点此查看本轮进度。")
            .setSmallIcon(android.R.drawable.ic_media_play).setOngoing(true).setContentIntent(open).build());
        if (intent != null) {
            client = intent.getStringExtra("client");
        }
        if (!started) {
            started = true;
            wakeLock = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "BeatDance:training");
            wakeLock.acquire(60 * 60 * 1000L);
            multicast = getApplicationContext().getSystemService(WifiManager.class)
                .createMulticastLock("BeatDance-training");
            multicast.acquire();
            worker.scheduleWithFixedDelay(this::tick, 0, 18, TimeUnit.MILLISECONDS);
        }
        return START_NOT_STICKY;
    }

    private void tick() {
        try {
            JSONObject data = new JSONObject(Python.getInstance().getModule("mobile_studio")
                .callAttr("audio_tick", client, take, cursor).toString());
            if (!data.getBoolean("active")) {
                stopSelf();
                return;
            }
            String id = data.getString("id");
            if (!take.equals(id)) {
                take = id;
                cursor = 0;
                scheduled.clear();
                stopAudio();
            }
            long now = SystemClock.elapsedRealtimeNanos();
            boolean silent = muted || data.getBoolean("muted");
            JSONArray events = data.getJSONArray("events");
            for (int i = 0; i < events.length(); i++) {
                JSONObject event = events.getJSONObject(i);
                int seq = event.getInt("seq");
                if (event.getString("kind").equals("cutoff")) {
                    if (seq > cursor) stopAudio();
                } else if (event.has("target_mono") && scheduled.add(seq)) {
                    double delay = event.getDouble("target_mono") - data.getDouble("now");
                    if (!silent && delay >= -.08 && delay < 2) {
                        long time = now + (long) (delay * 1e9);
                        short[] pcm = render(event.getJSONObject("beat"), volume);
                        long prepared = generation;
                        worker.schedule(() -> { if (generation == prepared) play(event, id, pcm); }, Math.max(0, time - SystemClock.elapsedRealtimeNanos()),
                            TimeUnit.NANOSECONDS);
                    } else if (delay >= 2) {
                        scheduled.remove(seq);
                    } else {
                        receipt(event, id, false);
                    }
                }
                cursor = Math.max(cursor, seq);
            }
            if (silent) stopAudio();
        } catch (Exception error) {
            Log.e("BeatDance", "Training tick failed", error);
            stopSelf();
        }
    }

    private long generation;

    private void stopAudio() {
        generation++;
        for (AudioTrack track : playing) track.release();
        playing.clear();
    }

    private void play(JSONObject event, String id, short[] pcm) {
        if (muted || !take.equals(id) || pcm.length == 0) return;
        AudioTrack track = new AudioTrack.Builder()
            .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
            .setAudioFormat(new AudioFormat.Builder().setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setTransferMode(AudioTrack.MODE_STATIC).setBufferSizeInBytes(pcm.length * 2).build();
        if (track.write(pcm, 0, pcm.length) != pcm.length) {
            track.release();
            receipt(event, id, false);
            return;
        }
        playing.add(track);
        track.play();
        receipt(event, id, true);
        worker.schedule(() -> { if (playing.remove(track)) track.release(); }, 100 + pcm.length * 1000L / RATE, TimeUnit.MILLISECONDS);
    }

    private void receipt(JSONObject event, String id, boolean played) {
        Python.getInstance().getModule("mobile_studio").callAttr("audio_receipt", client, id,
            event.optInt("seq"), event.optDouble("at_s", 0), played);
    }

    static short[] render(JSONObject beat, float volume) throws Exception {
        double[] buffer = new double[RATE * 2];
        int end = 0;
        double secondsPerBeat = 60 / Math.max(30, beat.optDouble("drum_bpm", 120));
        double brightness = beat.optDouble("brightness", .5);
        JSONArray drums = beat.optJSONArray("notes");
        if (drums != null) for (int i = 0; i < drums.length(); i++) {
            JSONObject note = drums.getJSONObject(i);
            String instrument = note.getString("track");
            int start = (int) (RATE * Math.max(0, note.optDouble("offset_beats", 0) * secondsPerBeat));
            double frequency = switch (instrument) { case "kick" -> 54; case "wood" -> 660; case "rim" -> 840; default -> 210; };
            double length = instrument.equals("kick") ? .18 : .10;
            double velocity = note.optDouble("velocity", .5) * .55;
            int noise = 0x14a058a5;
            double phase = 0;
            for (int point = 0; point < length * RATE && start + point < buffer.length; point++) {
                double x = point / (double) RATE;
                phase += 2 * Math.PI * (frequency + (instrument.equals("kick") ? 100 * Math.exp(-x * 28) : 0)) / RATE;
                noise = noise * 1664525 + 1013904223;
                double random = noise / (double) Integer.MAX_VALUE;
                double timbre = switch (instrument) {
                    case "kick", "wood", "rim" -> Math.sin(phase);
                    case "hat", "clap" -> random;
                    default -> .3 * Math.sin(phase) + .7 * random;
                };
                buffer[start + point] += velocity * timbre * Math.exp(-x * 6 / length) * (.6 + .4 * brightness);
                end = Math.max(end, start + point + 1);
            }
        }
        JSONObject music = beat.optJSONObject("music");
        JSONArray pitches = music == null ? null : music.optJSONArray("notes");
        if (pitches != null) for (int i = 0; i < pitches.length(); i++) {
            JSONObject note = pitches.getJSONObject(i);
            double from = note.getDouble("start_s");
            int start = (int) (RATE * Math.max(0, from - beat.optDouble("target_s", from)));
            double duration = Math.max(.012, note.getDouble("end_s") - from);
            double frequency = 440 * Math.pow(2, (note.getDouble("midi") - 69) / 12);
            double velocity = .16 * note.optDouble("velocity", .5);
            for (int point = 0; point < duration * RATE && start + point < buffer.length; point++) {
                double x = point / (double) RATE;
                double envelope = Math.min(1, x / .008) * Math.min(1, (duration - x) / .045);
                buffer[start + point] += Math.sin(2 * Math.PI * x * frequency) * velocity * envelope;
                end = Math.max(end, start + point + 1);
            }
        }
        short[] pcm = new short[end];
        for (int i = 0; i < end; i++) pcm[i] = (short) (32767 * Math.max(-1, Math.min(1, buffer[i] * volume)));
        return pcm;
    }

    @Override public void onDestroy() {
        worker.execute(this::stopAudio);
        worker.shutdown();
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        if (multicast != null && multicast.isHeld()) multicast.release();
        super.onDestroy();
    }
}
