#ifndef AGOGE_MQTT_DELIVERY_FILTER_H
#define AGOGE_MQTT_DELIVERY_FILTER_H

#include <stdbool.h>
#include <string.h>

/* Match the publisher roots and subscriber accounts created by DigitalTwinBroker. */
static bool agoge_application_delivery(const char *username, const char *topic, bool retained)
{
    static const char user_prefix[] = "agoge-twin-";
    static const char user_suffix[] = "-subscriber";
    static const char topic_prefix[] = "agoge/twin/";
    const size_t prefix_len = sizeof(user_prefix) - 1;
    const char *session;
    const char *path;
    const char *separator;
    size_t project_len;

    if (retained || !username || !topic
            || strncmp(username, user_prefix, prefix_len)
            || strncmp(topic, topic_prefix, sizeof(topic_prefix) - 1)) {
        return false;
    }
    session = username + prefix_len;
    if (strspn(session, "0123456789abcdef") != 32 || strcmp(session + 32, user_suffix)) {
        return false;
    }
    path = topic + sizeof(topic_prefix) - 1;
    separator = strchr(path, '/');
    if (!separator) {
        return false;
    }
    project_len = (size_t)(separator - path);
    if (project_len == 8 && !strncmp(path, "physical", 8)) {
        const char *number = separator + 1;
        /* An actual Agoge project can also be named physical. Check both roots. */
        if (number[0] == '9' && strspn(number, "0123456789") == 5
                && (number[5] == '\0' || number[5] == '/')) {
            return true;
        }
    }
    if (project_len < 6 || project_len > 30 || path[0] < 'a' || path[0] > 'z'
            || path[project_len - 1] == '-'
            || strspn(path, "abcdefghijklmnopqrstuvwxyz0123456789-") != project_len) {
        return false;
    }
    path = separator + 1;
    return !strncmp(path, session, 32) && (path[32] == '\0' || path[32] == '/');
}

#endif
