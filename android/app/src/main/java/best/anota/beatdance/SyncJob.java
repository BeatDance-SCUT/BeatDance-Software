package best.anota.beatdance;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.util.Log;
import org.json.JSONObject;

public final class SyncJob extends JobService {
    static void schedule(Context context) {
        JobScheduler scheduler = context.getSystemService(JobScheduler.class);
        ComponentName service = new ComponentName(context, SyncJob.class);
        if (scheduler.getPendingJob(30) == null) {
            scheduler.schedule(new JobInfo.Builder(30, service).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPeriodic(15 * 60 * 1000L).build());
        }
        if (scheduler.getPendingJob(31) == null) {
            scheduler.schedule(new JobInfo.Builder(31, service).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
        }
    }

    @Override public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            boolean retry = false;
            try {
                StudioRuntime.sync(this, "sync", new JSONObject());
            } catch (java.io.IOException error) {
                retry = true;
            } catch (Exception error) {
                Log.w("BeatDance", "Cloud sync paused: " + error.getClass().getSimpleName());
            }
            jobFinished(params, retry);
        }, "studio-cloud-job").start();
        return true;
    }

    @Override public boolean onStopJob(JobParameters params) { return true; }
}
