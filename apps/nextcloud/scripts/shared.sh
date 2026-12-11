# Show Mu3Lab's shared folders, media libraries and backups in Nextcloud, each to exactly the people
# Settings > Storage gives it to (sh in the app container, as root; ctl/drives/storage.py sends the list).
#
# $1 is a JSON list of {title, dir, users, present, media, sftp}: "users" null means everyone, [] nobody;
# "sftp" (host, root, user, password, readonly) is a library on another machine, through its media share.
# A folder's mount is found again by its folder (datadir), so changing who sees it never replaces it
# and share links made from it keep working. Folders whose drive is missing ("present": false) keep
# their mount untouched; Nextcloud shows them as unavailable until the drive is back.
# Mounts of folders Mu3Lab no longer lists are removed. Mounts Mu3Lab didn't make are never touched.
set -eu
[ $# -eq 1 ] || { echo "MU3LAB_ERROR Nextcloud's shared folders need their list"; exit 2; }
php -- "$1" <<'PHP'
<?php
$spec = json_decode($argv[1] ?? '', true);
if (!is_array($spec)) {
    echo "MU3LAB_ERROR The shared folder list could not be read\n";
    exit(2);
}

function occ(array $args, ?string &$out = null): int
{
    $command = 'cd /var/www/html && runuser -u www-data -- php occ '
        . implode(' ', array_map('escapeshellarg', $args)) . ' 2>&1';
    exec($command, $lines, $rc);
    $out = implode("\n", $lines);
    return $rc;
}

function must(array $args, string $what): string
{
    if (occ($args, $out) !== 0) {
        echo "MU3LAB_ERROR Nextcloud could not $what: " . substr($out, -300) . "\n";
        exit(3);
    }
    return $out;
}

$known = [];
function exists(string $uid): bool
{
    global $known;
    if (!array_key_exists($uid, $known)) {
        // People appear in Nextcloud after their first sign-in; until then the upkeep tries again.
        $known[$uid] = occ(['user:info', $uid, '--output=json']) === 0;
    }
    return $known[$uid];
}

must(['app:enable', 'files_external'], 'enable external storage');
$managed = ['/mnt/mu3lab-drives/', '/mnt/mu3lab-drives-ro/', '/mnt/mu3lab-media/', '/mnt/mu3lab-media-ro/'];
$listed = json_decode(must(['files_external:list', '--output=json'], 'list its folders'), true) ?: [];
$byDir = [];
foreach ($listed as $mount) {
    $dir = rtrim((string)($mount['configuration']['datadir'] ?? ''), '/');
    $host = (string)($mount['configuration']['host'] ?? '');
    if (substr($host, -5) === ':7736') {
        // A library on another machine, through its media share (ctl/machines/media_share.py).
        $readonly = filter_var($mount['options']['readonly'] ?? false, FILTER_VALIDATE_BOOLEAN);
        $dir = 'sftp://' . $host . '/' . trim((string)($mount['configuration']['root'] ?? ''), '/') . ($readonly ? '#ro' : '');
    }
    $ours = $dir === '/mnt/mu3lab-backups' || strpos($dir, 'sftp://') === 0;
    foreach ($managed as $prefix) {
        $ours = $ours || strpos($dir, $prefix) === 0;
    }
    if ($ours) {
        $byDir[$dir][] = $mount;
    }
}

$wanted = [];
foreach ($spec as $entry) {
    $dir = rtrim((string)$entry['dir'], '/');
    $wanted[$dir] = true;
    $mounts = $byDir[$dir] ?? [];
    // One mount per folder: an extra one (an interrupted earlier run) goes.
    foreach (array_slice($mounts, 1) as $extra) {
        must(['files_external:delete', '--yes', (string)$extra['mount_id']], 'remove a duplicate folder');
    }
    $mount = $mounts[0] ?? null;
    $users = $entry['users'];
    if (is_array($users)) {
        $users = array_values(array_filter(array_map('strval', $users), 'exists'));
        sort($users);
        if (!$users) {
            // Nobody (who has used Nextcloud yet) sees it at this level.
            if ($mount) {
                must(['files_external:delete', '--yes', (string)$mount['mount_id']], 'remove ' . $entry['title']);
            }
            continue;
        }
    }
    if (!$mount && !empty($entry['sftp'])) {
        if (empty($entry['present'])) {
            continue;
        }
        $sftp = $entry['sftp'];
        $created = must(
            ['files_external:create', '/' . $entry['title'], 'sftp', 'password::password',
             '-c', 'host=' . $sftp['host'], '-c', 'root=' . $sftp['root'],
             '-c', 'user=' . $sftp['user'], '-c', 'password=' . $sftp['password']],
            'add the ' . $entry['title'] . ' folder'
        );
        if (!preg_match('/(\d+)\s*$/', $created, $match)) {
            echo "MU3LAB_ERROR Nextcloud did not say which folder it added\n";
            exit(3);
        }
        $mount = ['mount_id' => (int)$match[1], 'applicable_users' => [], 'applicable_groups' => []];
        if (!empty($sftp['readonly'])) {
            must(['files_external:option', (string)$mount['mount_id'], 'readonly', 'true'], 'keep ' . $entry['title'] . ' read-only');
        }
    }
    if (!$mount) {
        if (empty($entry['present']) || !is_dir($dir)) {
            continue;
        }
        if (!empty($entry['media'])) {
            // Nextcloud writes as www-data; the media apps run as root and still read and write.
            exec('chown -R www-data:www-data ' . escapeshellarg($dir));
        }
        $created = must(
            ['files_external:create', '/' . $entry['title'], 'local', 'null::null', '-c', 'datadir=' . $dir],
            'add the ' . $entry['title'] . ' folder'
        );
        if (!preg_match('/(\d+)\s*$/', $created, $match)) {
            echo "MU3LAB_ERROR Nextcloud did not say which folder it added\n";
            exit(3);
        }
        $mount = ['mount_id' => (int)$match[1], 'applicable_users' => [], 'applicable_groups' => []];
    }
    $id = (string)$mount['mount_id'];
    // Look for changes on each visit, or files added outside Nextcloud never appear.
    must(['files_external:option', $id, 'filesystem_check_changes', '1'], 'keep ' . $entry['title'] . ' up to date');
    // Share links and shares from it, like from anyone's own files.
    must(['files_external:option', $id, 'enable_sharing', 'true'], 'allow sharing from ' . $entry['title']);
    $haveUsers = array_map('strval', $mount['applicable_users'] ?? []);
    $haveGroups = array_map('strval', $mount['applicable_groups'] ?? []);
    sort($haveUsers);
    if ($users === null) {
        if ($haveUsers || $haveGroups) {
            must(['files_external:applicable', $id, '--remove-all'], 'show ' . $entry['title'] . ' to everyone');
        }
        continue;
    }
    if ($users === $haveUsers && !$haveGroups) {
        continue;
    }
    // Additions and removals in one call: the folder is never left open to everyone in between.
    $args = ['files_external:applicable', $id];
    foreach (array_diff($users, $haveUsers) as $uid) {
        $args[] = '--add-user=' . $uid;
    }
    foreach (array_diff($haveUsers, $users) as $uid) {
        $args[] = '--remove-user=' . $uid;
    }
    foreach ($haveGroups as $gid) {
        $args[] = '--remove-group=' . $gid;
    }
    must($args, 'choose who sees ' . $entry['title']);
}
foreach ($byDir as $dir => $mounts) {
    if (!isset($wanted[$dir])) {
        foreach ($mounts as $mount) {
            must(['files_external:delete', '--yes', (string)$mount['mount_id']], 'remove a folder no longer shared');
        }
    }
}
echo "MU3LAB_SHARED_OK\n";
PHP
