<?php
// Unpacks exports (.zip, from Google Takeout or Dropbox) into a person's own Nextcloud files,
// then lets Nextcloud see them. Run as www-data by apps/nextcloud/hooks.py, one import at a time.
// Arguments: the person's Nextcloud username, the folder to unpack into (relative to their files),
// then each zip (relative to their files). Prints MU3LAB_OUTPUT files=<n> or MU3LAB_ERROR <why>.
declare(strict_types=1);

$args = array_slice($argv, 1);
if (count($args) < 3) {
    echo "MU3LAB_ERROR nothing to unpack\n";
    exit(3);
}
[$user, $into] = $args;
$zips = array_slice($args, 2);
if (!preg_match('/^[A-Za-z0-9@._ -]{1,64}$/', $user)) {
    echo "MU3LAB_ERROR unexpected Nextcloud username\n";
    exit(3);
}
$files = "/var/www/html/data/$user/files";

/** A relative path with no way out of the person's files; null when it has one. */
function clean(string $path): ?string
{
    $path = str_replace('\\', '/', $path);
    if ($path === '' || $path[0] === '/' || str_contains($path, "\0")) {
        return null;
    }
    $parts = [];
    foreach (explode('/', $path) as $part) {
        if ($part === '' || $part === '.') {
            continue;
        }
        if ($part === '..') {
            return null;
        }
        $parts[] = $part;
    }
    return $parts ? implode('/', $parts) : null;
}

/** A name not used yet in its folder: "photo.jpg", then "photo (2).jpg". */
function free(string $path): string
{
    if (!file_exists($path)) {
        return $path;
    }
    $info = pathinfo($path);
    $ext = isset($info['extension']) ? '.' . $info['extension'] : '';
    for ($n = 2; ; $n++) {
        $candidate = $info['dirname'] . '/' . $info['filename'] . " ($n)" . $ext;
        if (!file_exists($candidate)) {
            return $candidate;
        }
    }
}

$target = clean($into);
if ($target === null) {
    echo "MU3LAB_ERROR unexpected folder name\n";
    exit(3);
}
$count = 0;
foreach ($zips as $relative) {
    $source = clean($relative);
    if ($source === null || !is_file("$files/$source")) {
        echo "MU3LAB_ERROR $relative is not in your files\n";
        exit(3);
    }
    $zip = new ZipArchive();
    if ($zip->open("$files/$source", ZipArchive::RDONLY) !== true) {
        echo "MU3LAB_ERROR $relative is not a zip file Mu3Lab can open\n";
        exit(3);
    }
    for ($i = 0; $i < $zip->numFiles; $i++) {
        $name = (string) $zip->getNameIndex($i);
        // Google Takeout wraps Drive files in Takeout/Drive/; keep what is inside.
        foreach (['Takeout/Drive/', 'Takeout/'] as $prefix) {
            if (str_starts_with($name, $prefix)) {
                $name = substr($name, strlen($prefix));
                break;
            }
        }
        $entry = clean($name);
        if ($entry === null) {
            continue; // a folder entry, or a name that tries to leave the folder
        }
        $dest = "$files/$target/$entry";
        if (str_ends_with($name, '/')) {
            @mkdir($dest, 0770, true);
            continue;
        }
        @mkdir(dirname($dest), 0770, true);
        $in = $zip->getStream((string) $zip->getNameIndex($i));
        $out = $in ? fopen(free($dest), 'xb') : false;
        if (!$in || !$out) {
            echo "MU3LAB_ERROR could not unpack $entry\n";
            exit(4);
        }
        stream_copy_to_stream($in, $out);
        fclose($in);
        fclose($out);
        $count++;
    }
    $zip->close();
}
// Nextcloud lists only what its file cache knows: add the new folder to it.
$scan = proc_open(
    ['php', '/var/www/html/occ', 'files:scan', '--path=' . "$user/files/$target", '--quiet'],
    [1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
    $pipes
);
$status = is_resource($scan) ? proc_close($scan) : 1;
if ($status !== 0) {
    echo "MU3LAB_ERROR the files are unpacked, but Nextcloud did not list them yet\n";
    exit(5);
}
echo "MU3LAB_OUTPUT files=$count\n";
