/* Saudade Sync: the one program of the relay that needs Full Disk Access on macOS.
 *
 * It copies, for the user who runs it, WhatsApp Desktop's two databases and the profile pictures
 * into ~/Library/Caches/contacts-relay/out/whatsapp, and nothing else. Built with -DSAUDADE_VOICE
 * (the owner turned voice messages on: `mac_relay.py voice on`, then `whatsapp-app`), it also
 * copies the audio files of the voice messages, by the paths WhatsApp's own database gives them:
 * no picture, video or other file. Whether it does is part of the program itself, so nothing
 * else on the computer can turn it on. Giving Full Disk Access to this app instead of to Python
 * means no other script gains anything by it:
 *   - both folders are fixed here: arguments and environment variables are never read;
 *   - it opens no network connection and starts no other program;
 *   - it never follows a symbolic link, in WhatsApp's folder or in the destination, so it cannot
 *     be led to read or to write elsewhere;
 *   - `mac_relay.py whatsapp-app` signs it with the hardened runtime, so no library can be
 *     injected into it, and macOS ties the permission to this exact binary: a changed or
 *     replaced one loses it.
 *
 * The outcome goes to status.txt: "ok", "denied" (no permission), "missing" (no WhatsApp) or
 * "failed". Never a name or any content.
 */
#define _GNU_SOURCE
#define _DARWIN_C_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pwd.h>
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef SQLITE_OPEN_NOFOLLOW
#define SQLITE_OPEN_NOFOLLOW 0x01000000
#endif
#define SOURCE "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
static const char *const SOURCE_STEPS[] = {"Library", "Group Containers", "group.net.whatsapp.WhatsApp.shared", NULL};
#define PHOTO_MAX 2000000 /* the same limit as mac_relay.py */

static const char *const TARGET[] = {"Library", "Caches", "contacts-relay", "out", "whatsapp", NULL};

enum outcome { OK, DENIED, MISSING, FAILED };
static const char *const WORD[] = {"ok\n", "denied\n", "missing\n", "failed\n"};

static enum outcome why(int err) {
    if (err == EPERM || err == EACCES) return DENIED;
    return err == ENOENT || err == ENOTDIR ? MISSING : FAILED;
}

/* The real home folder from the user database: $HOME could be set by whoever starts this. */
static int home_folder(char *out) {
#ifdef SAUDADE_TEST_HOME /* only the test suite compiles it with this */
    return realpath(SAUDADE_TEST_HOME, out) ? 0 : -1;
#else
    struct passwd *me = getpwuid(getuid());
    return me && me->pw_dir && realpath(me->pw_dir, out) ? 0 : -1;
#endif
}

/* Opens (creating what is missing) a folder inside another, refusing a symbolic link. */
static int folder_in(int parent, const char *name) {
    if (mkdirat(parent, name, 0700) != 0 && errno != EEXIST) return -1;
    return openat(parent, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
}

/* The address of a database to be read as a file that nobody is changing: no lock is taken
 * and nothing is written beside it. */
static int still_database(char *out, size_t room, const char *folder, const char *name) {
    static const char HEX[] = "0123456789ABCDEF";
    char path[PATH_MAX];
    size_t n = 0;
    const char *c;

    if (snprintf(path, sizeof path, "%s/%s", folder, name) >= (int)sizeof path || room < 32) return -1;
    memcpy(out, "file:", 5);
    n = 5;
    for (c = path; *c; c++) {
        if (n + 16 >= room) return -1;
        if (*c == '%' || *c == '?' || *c == '#') { /* the three characters an address reads differently */
            out[n++] = '%';
            out[n++] = HEX[(unsigned char)*c >> 4];
            out[n++] = HEX[(unsigned char)*c & 15];
        } else {
            out[n++] = *c;
        }
    }
    memcpy(out + n, "?immutable=1", 13);
    return 0;
}

/* Whether the database is a plain file with nothing waiting in a write-ahead file beside it,
 * so that the file alone is the whole database -> its size and time in `st`. */
static int whole_in_one_file(int folder, const char *name, struct stat *st) {
    char wal[NAME_MAX];
    struct stat beside;

    if (snprintf(wal, sizeof wal, "%s-wal", name) >= (int)sizeof wal) return 0;
    if (fstatat(folder, name, st, AT_SYMLINK_NOFOLLOW) != 0 || !S_ISREG(st->st_mode)) return 0;
    if (fstatat(folder, wal, &beside, AT_SYMLINK_NOFOLLOW) != 0) return errno == ENOENT;
    return S_ISREG(beside.st_mode) && beside.st_size == 0;
}

/* One consistent copy of the database at `from` (a path, or an address with `more` flags)
 * into the new file `to`. */
static enum outcome copy_pages(const char *from, int more, const char *to) {
    sqlite3 *src = NULL, *dst = NULL;
    sqlite3_backup *backup;
    enum outcome result = FAILED;
    int code, tries = 0;

    if (sqlite3_open_v2(from, &src, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOFOLLOW | more, NULL) == SQLITE_OK
        && sqlite3_open_v2(to, &dst, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_NOFOLLOW, NULL) == SQLITE_OK) {
        backup = sqlite3_backup_init(dst, "main", src, "main");
        if (backup) {
            do {
                code = sqlite3_backup_step(backup, -1);
                if (code == SQLITE_BUSY || code == SQLITE_LOCKED) sqlite3_sleep(250);
            } while ((code == SQLITE_BUSY || code == SQLITE_LOCKED) && ++tries < 240);
            if (sqlite3_backup_finish(backup) == SQLITE_OK && code == SQLITE_DONE) result = OK;
        }
    }
    if (dst && sqlite3_close(dst) != SQLITE_OK) result = FAILED;
    if (src) sqlite3_close(src);
    return result;
}

/* A consistent copy of a live database (WhatsApp may be writing), put in place in one step. */
static enum outcome copy_database(const char *source, int source_folder, int target, const char *target_path,
                                  const char *name) {
    char from[PATH_MAX], part[NAME_MAX], to[PATH_MAX], address[PATH_MAX * 3 + 32];
    struct stat st, after;
    int probe, code;
    enum outcome result;

    if (snprintf(from, sizeof from, "%s/%s", source, name) >= (int)sizeof from
        || snprintf(part, sizeof part, "%s.tmp", name) >= (int)sizeof part
        || snprintf(to, sizeof to, "%s/%s", target_path, part) >= (int)sizeof to) return FAILED;
    /* Tells "no permission" from "not there"; and the database must be a plain file, never a
     * link to some other one this program could read. */
    probe = openat(source_folder, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (probe < 0) return why(errno);
    code = fstat(probe, &st) == 0 && S_ISREG(st.st_mode);
    close(probe);
    if (!code) return FAILED;
    if (unlinkat(target, part, 0) != 0 && errno != ENOENT) return FAILED;
    result = copy_pages(from, 0, to);
    /* WhatsApp keeps its database in write-ahead mode. Left closed, with no write-ahead file
     * beside it, some systems cannot open it for reading alone (that needs a helper file made
     * in WhatsApp's folder). The file is then the whole database: read it as it stands, and
     * keep the copy only if nothing touched the file meanwhile. */
    if (result != OK && whole_in_one_file(source_folder, name, &st)
        && still_database(address, sizeof address, source, name) == 0) {
        unlinkat(target, part, 0);
        result = copy_pages(address, SQLITE_OPEN_URI, to);
        if (result == OK && !(whole_in_one_file(source_folder, name, &after) && after.st_size == st.st_size
                              && after.st_mtime == st.st_mtime && after.st_ino == st.st_ino))
            result = FAILED;
    }
    if (result == OK && renameat(target, part, target, name) != 0) result = FAILED;
    if (result != OK) unlinkat(target, part, 0);
    return result;
}

/* One plain file of at most `max` bytes, put in place in one step. What is opened is looked at
 * again (it could have been swapped since it was listed): never a pipe, a device or a bigger file. */
static int copy_file(int from_dir, int to_dir, const char *name, const struct stat *st, off_t max) {
    char buffer[65536];
    ssize_t n = 0;
    off_t total = 0;
    struct stat now;
    struct timespec times[2] = {{0, 0}, {0, 0}};
    int bad = 0, in, out;

    in = openat(from_dir, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (in < 0) return -1;
    if (fstat(in, &now) != 0 || !S_ISREG(now.st_mode) || now.st_size > max
        || (unlinkat(to_dir, ".part", 0) != 0 && errno != ENOENT)
        || (out = openat(to_dir, ".part", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600)) < 0) {
        close(in);
        return -1;
    }
    while (!bad && (n = read(in, buffer, sizeof buffer)) > 0) {
        total += n;
        bad = total > max || write(out, buffer, (size_t)n) != n;
    }
    times[0].tv_sec = times[1].tv_sec = st->st_mtime; /* so an unchanged picture is not copied again */
    if (n < 0 || futimens(out, times) != 0) bad = 1;
    if (close(out) != 0) bad = 1;
    close(in);
    if (!bad && renameat(to_dir, ".part", to_dir, name) == 0) return 0;
    unlinkat(to_dir, ".part", 0);
    return -1;
}

/* The profile pictures, only the new or changed ones. A missing one does not stop the rest. */
static void copy_photos(int source_folder, int target) {
    struct dirent *entry;
    struct stat st, have;
    int media, from, to;
    DIR *list;

    media = openat(source_folder, "Media", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (media < 0) return;
    from = openat(media, "Profile", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    close(media);
    if (from < 0) return;
    to = folder_in(target, "Profile");
    list = to < 0 ? NULL : fdopendir(from);
    if (!list) {
        close(from);
        if (to >= 0) close(to);
        return;
    }
    while ((entry = readdir(list))) {
        if (entry->d_name[0] == '.' || fstatat(from, entry->d_name, &st, AT_SYMLINK_NOFOLLOW) != 0
            || !S_ISREG(st.st_mode) || st.st_size > PHOTO_MAX) continue;
        if (fstatat(to, entry->d_name, &have, AT_SYMLINK_NOFOLLOW) == 0 && S_ISREG(have.st_mode)
            && have.st_size == st.st_size && have.st_mtime == st.st_mtime) continue;
        copy_file(from, to, entry->d_name, &st, PHOTO_MAX);
    }
    closedir(list);
    close(to);
}

#ifdef SAUDADE_VOICE
#define VOICE_MAX 52428800 /* 50 MB a file, the same limit as Saudade's voice.py */
#define SENT_LIST "voice-sent.txt"
#define SENT_MAX 16777216 /* bytes of that list read at most */
#define DEPTH_MAX 16

/* A file an earlier run already delivered: the media row, and the file's size and date. */
struct sent {
    long long pk, size, mtime;
};

static int by_sent(const void *a, const void *b) {
    const struct sent *x = a, *y = b;
    if (x->pk != y->pk) return x->pk < y->pk ? -1 : 1;
    if (x->size != y->size) return x->size < y->size ? -1 : 1;
    if (x->mtime != y->mtime) return x->mtime < y->mtime ? -1 : 1;
    return 0;
}

/* What mac_relay.py wrote down after each delivery ("row size date" a line), so a file that
 * already went is not copied again. Numbers only; a line that is not three numbers is skipped. */
static struct sent *read_sent(int target, size_t *count) {
    struct sent *list = NULL, one;
    struct stat st;
    char *text, *line, *end;
    size_t room = 0;
    ssize_t n, got = 0;
    int in;

    *count = 0;
    in = openat(target, SENT_LIST, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC); /* never waits on a pipe put there */
    if (in < 0) return NULL;
    if (fstat(in, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > SENT_MAX
        || !(text = malloc((size_t)st.st_size + 1))) {
        close(in);
        return NULL;
    }
    while (got < st.st_size && (n = read(in, text + got, (size_t)(st.st_size - got))) > 0) got += n;
    close(in);
    text[got] = '\0';
    for (line = text; *line; line = *end ? end + 1 : end) {
        end = strchr(line, '\n');
        if (!end) end = line + strlen(line);
        if (sscanf(line, "%lld %lld %lld", &one.pk, &one.size, &one.mtime) != 3) continue;
        if (*count == room) {
            struct sent *more = realloc(list, (room ? room * 2 : 1024) * sizeof *list);
            if (!more) break;
            list = more;
            room = room ? room * 2 : 1024;
        }
        list[(*count)++] = one;
    }
    free(text);
    if (list) qsort(list, *count, sizeof *list, by_sent);
    return list;
}

static int voice_name(const char *name) {
    static const char *const KINDS[] = {"opus", "ogg", "oga", "m4a", "mp4", "aac", "mp3", "amr", "wav", "caf", NULL};
    const char *dot = strrchr(name, '.');
    int i;

    if (!dot || dot == name) return 0;
    for (i = 0; KINDS[i]; i++)
        if (strcasecmp(dot + 1, KINDS[i]) == 0) return 1;
    return 0;
}

/* One voice message's audio, by the path WhatsApp's database gives it. The path is followed one
 * folder at a time from Message/, never through a link and never upwards, on both sides; only a
 * plain audio file of a sane size is copied, and only when no earlier run delivered it. */
static void copy_voice_file(int from_root, int to_root, const char *path, long long pk,
                            const struct sent *sent, size_t n_sent) {
    char text[PATH_MAX];
    char *step[DEPTH_MAX], *name, *rest;
    struct stat st, have;
    struct sent key;
    int n = 0, i, from, to, next;

    if (strlen(path) >= sizeof text) return;
    strcpy(text, path);
    name = text;
    while (*name == '/') name++;
    if (strncmp(name, "Message/", 8) == 0) name += 8;
    for (; name; name = rest) {
        rest = strchr(name, '/');
        if (rest) *rest++ = '\0';
        if (!*name) continue;
        if (name[0] == '.' || n == DEPTH_MAX) return; /* no "..", no hidden names, no endless depth */
        step[n++] = name;
    }
    if (n < 1 || !voice_name(step[n - 1])) return;

    from = dup(from_root);
    for (i = 0; i < n - 1 && from >= 0; i++) {
        next = openat(from, step[i], O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(from);
        from = next;
    }
    if (from < 0) return;
    if (fstatat(from, step[n - 1], &st, AT_SYMLINK_NOFOLLOW) != 0 || !S_ISREG(st.st_mode)
        || st.st_size <= 0 || st.st_size > VOICE_MAX) {
        close(from);
        return;
    }
    key.pk = pk;
    key.size = (long long)st.st_size;
    key.mtime = (long long)st.st_mtime;
    if (n_sent && bsearch(&key, sent, n_sent, sizeof key, by_sent)) {
        close(from);
        return;
    }
    to = dup(to_root);
    for (i = 0; i < n - 1 && to >= 0; i++) {
        next = folder_in(to, step[i]);
        close(to);
        to = next;
    }
    if (to >= 0) {
        if (fstatat(to, step[n - 1], &have, AT_SYMLINK_NOFOLLOW) != 0 || !S_ISREG(have.st_mode)
            || have.st_size != st.st_size || have.st_mtime != st.st_mtime)
            copy_file(from, to, step[n - 1], &st, VOICE_MAX);
        close(to);
    }
    close(from);
}

/* The audio of the voice messages: the rows come from the copy of the database just made, the
 * files from WhatsApp's Message/ folder. A missing file (WhatsApp cleans up) does not stop the rest. */
static void copy_voice(int source_folder, int target, const char *target_path) {
    char address[PATH_MAX * 3 + 32];
    const unsigned char *text;
    sqlite3 *db = NULL;
    sqlite3_stmt *rows = NULL;
    struct sent *sent;
    size_t n_sent = 0;
    int from, to;

    from = openat(source_folder, "Message", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (from < 0) return;
    to = folder_in(target, "Message");
    if (to < 0 || still_database(address, sizeof address, target_path, "ChatStorage.sqlite") != 0) {
        if (to >= 0) close(to);
        close(from);
        return;
    }
    sent = read_sent(target, &n_sent);
    if (sqlite3_open_v2(address, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI | SQLITE_OPEN_NOFOLLOW, NULL) == SQLITE_OK
        && sqlite3_prepare_v2(db,
                              "SELECT i.Z_PK, i.ZMEDIALOCALPATH FROM ZWAMESSAGE m"
                              " JOIN ZWAMEDIAITEM i ON i.Z_PK = m.ZMEDIAITEM"
                              " WHERE m.ZMESSAGETYPE = 3 AND i.ZMEDIALOCALPATH IS NOT NULL",
                              -1, &rows, NULL) == SQLITE_OK) {
        while (sqlite3_step(rows) == SQLITE_ROW) {
            text = sqlite3_column_text(rows, 1);
            if (text && sqlite3_column_bytes(rows, 1) == (int)strlen((const char *)text))
                copy_voice_file(from, to, (const char *)text, (long long)sqlite3_column_int64(rows, 0), sent, n_sent);
        }
    }
    if (rows) sqlite3_finalize(rows);
    if (db) sqlite3_close(db);
    free(sent);
    close(to);
    close(from);
}
#endif

static void say(int target, enum outcome result) {
    int out;
    unlinkat(target, "status.part", 0);
    out = openat(target, "status.part", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (out < 0) return;
    if (write(out, WORD[result], strlen(WORD[result])) == (ssize_t)strlen(WORD[result]))
        renameat(target, "status.part", target, "status.txt");
    close(out);
}

int main(void) {
    char home[PATH_MAX], source[PATH_MAX], target_path[PATH_MAX];
    int folder, next, i, from, from_error = 0;
    struct stat there;
    size_t used;
    enum outcome result, book;

    umask(077);
    if (home_folder(home) != 0 || snprintf(source, sizeof source, "%s/%s", home, SOURCE) >= (int)sizeof source) return 1;
    /* WhatsApp's folder, one step at a time from the home folder and never through a link. */
    from = open(home, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    for (i = 0; SOURCE_STEPS[i] && from >= 0; i++) {
        next = openat(from, SOURCE_STEPS[i], O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        from_error = errno;
        /* Something is there that is no folder (a link, on some systems): not the same as "no WhatsApp". */
        if (next < 0 && from_error == ENOTDIR && fstatat(from, SOURCE_STEPS[i], &there, AT_SYMLINK_NOFOLLOW) == 0)
            from_error = ELOOP;
        close(from);
        from = next;
    }
    folder = open(home, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    used = (size_t)snprintf(target_path, sizeof target_path, "%s", home);
    for (i = 0; TARGET[i] && folder >= 0; i++) {
        if (used + strlen(TARGET[i]) + 2 > sizeof target_path) return 1;
        used += (size_t)snprintf(target_path + used, sizeof target_path - used, "/%s", TARGET[i]);
        next = folder_in(folder, TARGET[i]);
        close(folder);
        folder = next;
    }
    if (folder < 0) return 1;
    if (from < 0) {
        result = why(from_error);
    } else {
        result = copy_database(source, from, folder, target_path, "ChatStorage.sqlite");
        if (result == OK) {
            book = copy_database(source, from, folder, target_path, "ContactsV2.sqlite");
            if (book != OK && book != MISSING) result = book;
            copy_photos(from, folder);
#ifdef SAUDADE_VOICE
            copy_voice(from, folder, target_path);
#endif
        }
        close(from);
    }
    say(folder, result);
    close(folder);
    return result == OK ? 0 : 1;
}
