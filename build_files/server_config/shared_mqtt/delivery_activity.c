/* Mosquitto 2.1+ plugin. Observe outgoing deliveries without changing them. */
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <mosquitto.h>

#include "delivery_filter.h"

#define ACTIVITY_PATH "/run/agoge-mqtt-activity/sample"
#define ACTIVITY_TEMP "/run/agoge-mqtt-activity/.sample-XXXXXX"

MOSQUITTO_PLUGIN_DECLARE_VERSION(5);

static uint64_t deliveries;
static time_t last_sample;
static char epoch[37];

static int message_out(int event, void *data, void *userdata)
{
    const struct mosquitto_evt_message *message = data;
    (void)event;
    (void)userdata;
    if (message && message->client && deliveries < INT64_MAX
            && agoge_application_delivery(mosquitto_client_username(message->client),
                                          message->topic, message->retain)) {
        ++deliveries;
    }
    return MOSQ_ERR_SUCCESS;
}

static int sample(int event, void *data, void *userdata)
{
    struct mosquitto_evt_tick *tick = data;
    struct timespec now;
    char pending[] = ACTIVITY_TEMP;
    int fd, written, closed;
    (void)event;
    (void)userdata;

    /* Mosquitto 2.1 parks its event loop when there is no incoming traffic. */
    if (tick && (tick->next_s >= 5 || (tick->next_s == 0 && tick->next_ms == 0))) {
        tick->next_s = 5;
        tick->next_ms = 0;
    }
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0 || now.tv_sec - last_sample < 5) {
        return MOSQ_ERR_SUCCESS;
    }
    last_sample = now.tv_sec;
    fd = mkstemp(pending);
    if (fd < 0) {
        return MOSQ_ERR_SUCCESS;
    }
    written = dprintf(fd, "%jd %s %jd %" PRIu64 "\n", (intmax_t)getpid(), epoch,
                     (intmax_t)now.tv_sec, deliveries);
    closed = close(fd);
    if (written < 0 || closed != 0 || rename(pending, ACTIVITY_PATH) != 0) {
        unlink(pending);
    }
    return MOSQ_ERR_SUCCESS;
}

int mosquitto_plugin_init(mosquitto_plugin_id_t *id, void **userdata, struct mosquitto_opt *opts, int count)
{
    FILE *random_id = fopen("/proc/sys/kernel/random/uuid", "r");
    bool epoch_valid = random_id && fgets(epoch, sizeof(epoch), random_id) && strlen(epoch) == sizeof(epoch) - 1;
    (void)userdata;
    (void)opts;
    (void)count;
    if (random_id) {
        fclose(random_id);
    }

    /* A failed observer must never prevent the existing broker from serving. */
    deliveries = 0;
    last_sample = 0;
    if (!epoch_valid
            || mosquitto_callback_register(id, MOSQ_EVT_MESSAGE_OUT, message_out, NULL, NULL) != MOSQ_ERR_SUCCESS
            || mosquitto_callback_register(id, MOSQ_EVT_TICK, sample, NULL, NULL) != MOSQ_ERR_SUCCESS) {
        mosquitto_log_printf(MOSQ_LOG_WARNING, "Agoge MQTT activity monitoring unavailable.");
    }
    return MOSQ_ERR_SUCCESS;
}
