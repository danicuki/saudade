/* Saudade WhatsApp Copy: the one program of the relay that needs Full Disk Access on macOS.
 *
 * It copies, for the user who runs it, WhatsApp Desktop's two databases and the profile pictures
 * into ~/Library/Caches/contacts-relay/out/whatsapp, and nothing else. Giving Full Disk Access to
 * this app instead of to Python means no other script gains anything by it:
 *   - both folders are fixed here: arguments and environment variables are never read;
 *   - it opens no network connection and starts no other program;
 *   - it never follows a symbolic link in the destination, so it cannot be led to write elsewhere;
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
#include <sys/stat.h>
#include <unistd.h>

#ifndef SQLITE_OPEN_NOFOLLOW
#define SQLITE_OPEN_NOFOLLOW 0x01000000
#endif
#define SOURCE "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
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

/* A consistent copy of a live database (WhatsApp may be writing), put in place in one step. */
static enum outcome copy_database(const char *source, int target, const char *target_path, const char *name) {
    char from[PATH_MAX], part[NAME_MAX], to[PATH_MAX];
    int probe, code, tries = 0;
    sqlite3 *src = NULL, *dst = NULL;
    sqlite3_backup *backup;
    enum outcome result = FAILED;

    if (snprintf(from, sizeof from, "%s/%s", source, name) >= (int)sizeof from
        || snprintf(part, sizeof part, "%s.tmp", name) >= (int)sizeof part
        || snprintf(to, sizeof to, "%s/%s", target_path, part) >= (int)sizeof to) return FAILED;
    probe = open(from, O_RDONLY | O_CLOEXEC); /* tells "no permission" from "not there" */
    if (probe < 0) return why(errno);
    close(probe);
    if (unlinkat(target, part, 0) != 0 && errno != ENOENT) return FAILED;
    if (sqlite3_open_v2(from, &src, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK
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
    if (result == OK && renameat(target, part, target, name) != 0) result = FAILED;
    if (result != OK) unlinkat(target, part, 0);
    return result;
}

static int copy_file(int from_dir, int to_dir, const char *name, const struct stat *st) {
    char buffer[65536];
    ssize_t n = 0;
    struct timespec times[2] = {{0, 0}, {0, 0}};
    int bad = 0, in, out;

    in = openat(from_dir, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (in < 0) return -1;
    if ((unlinkat(to_dir, ".part", 0) != 0 && errno != ENOENT)
        || (out = openat(to_dir, ".part", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600)) < 0) {
        close(in);
        return -1;
    }
    while (!bad && (n = read(in, buffer, sizeof buffer)) > 0) bad = write(out, buffer, (size_t)n) != n;
    times[0].tv_sec = times[1].tv_sec = st->st_mtime; /* so an unchanged picture is not copied again */
    if (n < 0 || futimens(out, times) != 0) bad = 1;
    if (close(out) != 0) bad = 1;
    close(in);
    if (!bad && renameat(to_dir, ".part", to_dir, name) == 0) return 0;
    unlinkat(to_dir, ".part", 0);
    return -1;
}

/* The profile pictures, only the new or changed ones. A missing one does not stop the rest. */
static void copy_photos(const char *source, int target) {
    char path[PATH_MAX];
    struct dirent *entry;
    struct stat st, have;
    int from, to;
    DIR *list;

    if (snprintf(path, sizeof path, "%s/Media/Profile", source) >= (int)sizeof path) return;
    from = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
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
        copy_file(from, to, entry->d_name, &st);
    }
    closedir(list);
    close(to);
}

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
    int folder, next, i;
    size_t used;
    enum outcome result, book;

    umask(077);
    if (home_folder(home) != 0 || snprintf(source, sizeof source, "%s/%s", home, SOURCE) >= (int)sizeof source) return 1;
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
    result = copy_database(source, folder, target_path, "ChatStorage.sqlite");
    if (result == OK) {
        book = copy_database(source, folder, target_path, "ContactsV2.sqlite");
        if (book != OK && book != MISSING) result = book;
        copy_photos(source, folder);
    }
    say(folder, result);
    close(folder);
    return result == OK ? 0 : 1;
}
