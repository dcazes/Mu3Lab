<?php
// Prints one person's Wallos API key, found by email. Every Wallos account has one from the start, and it is
// reused: their Home widget may hold it too.
if (PHP_SAPI !== 'cli') {
    exit(1);
}
set_exception_handler(function (Throwable $error) {
    echo 'MU3LAB_ERROR ' . str_replace(["\r", "\n"], ' ', $error->getMessage()) . "\n";
    exit(1);
});
$email = strtolower(trim($argv[1] ?? ''));
if ($email === '') {
    throw new RuntimeException("the person's email is missing");
}
$db = new PDO('sqlite:/var/www/html/db/wallos.db');
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$found = $db->prepare('SELECT api_key FROM user WHERE lower(email) = ?');
$found->execute([$email]);
$key = (string) $found->fetchColumn();
if ($key === '') {
    throw new RuntimeException('Open Wallos once; chat connects after your account exists');
}
echo 'MU3LAB_OUTPUT api_key=' . $key . "\n";
