<?php
// One person's Wallos for leaving for good (apps/wallos/hooks.py), PHP on stdin as the web user:
//   export <email>    prints their subscriptions, categories, payment methods, currencies, household
//                     members, folders, look and logos as MU3LAB_OUTPUT data=<base64 JSON>
//   restore <email>   puts $MU3LAB_PAYLOAD (that JSON, prepended to this script by the hooks) into
//                     their new account, matching what Wallos already made for it by name
//   delete <email>    deletes every row of theirs and their account
// Notification settings hold passwords and tokens for other services, so they are left out.
if (PHP_SAPI !== 'cli') {
    exit(1);
}
set_exception_handler(function (Throwable $error) {
    echo 'MU3LAB_ERROR ' . str_replace(["\r", "\n"], ' ', $error->getMessage()) . "\n";
    exit(1);
});
$step = $argv[1] ?? '';
$email = strtolower(trim($argv[2] ?? ''));
if ($email === '') {
    throw new RuntimeException("the person's email is missing");
}
$db = new PDO('sqlite:/var/www/html/db/wallos.db');
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$db->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
$found = $db->prepare('SELECT * FROM user WHERE lower(email) = ?');
$found->execute([$email]);
$user = $found->fetch();
const LOGOS = '/var/www/html/images/uploads/logos/';
// Theirs, by user_id: what goes into the export and back.
const KEPT = ['categories', 'payment_methods', 'currencies', 'household', 'folders', 'subscriptions', 'settings', 'custom_colors'];
const PROFILE = ['main_currency', 'language', 'budget', 'firstname', 'lastname', 'budget_period_type',
    'budget_period_anchor_date', 'period_budget', 'use_custom_period', 'budget_period_second_day'];

function rows(PDO $db, string $table, int $user): array
{
    $query = $db->prepare("SELECT * FROM \"$table\" WHERE user_id = ?");
    $query->execute([$user]);
    return $query->fetchAll();
}

function tables_with_user(PDO $db): array
{
    $found = [];
    foreach ($db->query("SELECT name FROM sqlite_master WHERE type = 'table'") as $table) {
        foreach ($db->query('PRAGMA table_info("' . $table['name'] . '")') as $column) {
            if ($column['name'] === 'user_id') {
                $found[] = $table['name'];
            }
        }
    }
    return $found;
}

function insert(PDO $db, string $table, array $row): int
{
    $columns = array_keys($row);
    $sql = "INSERT INTO \"$table\" (" . implode(', ', array_map(fn($c) => "\"$c\"", $columns)) . ') VALUES ('
        . implode(', ', array_fill(0, count($columns), '?')) . ')';
    $db->prepare($sql)->execute(array_values($row));
    return (int) $db->lastInsertId();
}

if ($step === 'export') {
    if (!$user) {
        echo "MU3LAB_OUTPUT none=yes\n";
        exit(0);
    }
    $id = (int) $user['id'];
    $data = ['profile' => array_intersect_key($user, array_flip(PROFILE)), 'logos' => []];
    foreach (KEPT as $table) {
        $data[$table] = rows($db, $table, $id);
    }
    $ids = array_map(fn($row) => (int) $row['id'], $data['subscriptions']);
    foreach (['subscription_payers', 'subscription_categories'] as $table) {
        $data[$table] = [];
        if ($ids) {
            $data[$table] = $db->query("SELECT * FROM $table WHERE subscription_id IN (" . implode(',', $ids) . ')')->fetchAll();
        }
    }
    foreach ($data['subscriptions'] as $row) {
        $logo = basename((string) $row['logo']);
        if ($logo !== '' && is_file(LOGOS . $logo)) {
            $data['logos'][$logo] = base64_encode(file_get_contents(LOGOS . $logo));
        }
    }
    echo 'MU3LAB_OUTPUT count=' . count($data['subscriptions']) . "\n";
    echo 'MU3LAB_OUTPUT data=' . base64_encode(json_encode($data)) . "\n";
} elseif ($step === 'restore') {
    if (!$user) {
        echo "MU3LAB_ERROR NOT_YET they haven't opened Wallos yet\n";
        exit(3);
    }
    $id = (int) $user['id'];
    $data = json_decode(base64_decode($MU3LAB_PAYLOAD ?? ''), true);
    if (!is_array($data)) {
        throw new RuntimeException('the export of their subscriptions could not be read');
    }
    $db->beginTransaction();
    $map = [];
    // What Wallos made for the new account (its default categories, currencies…) is matched by name.
    foreach (['categories' => 'name', 'payment_methods' => 'name', 'currencies' => 'code', 'household' => 'name', 'folders' => 'name'] as $table => $key) {
        $have = [];
        foreach (rows($db, $table, $id) as $row) {
            $have[$row[$key]] = (int) $row['id'];
        }
        foreach ($data[$table] ?? [] as $row) {
            $old = (int) $row['id'];
            if (!isset($have[$row[$key]])) {
                unset($row['id']);
                $row['user_id'] = $id;
                $have[$row[$key]] = insert($db, $table, $row);
            }
            $map[$table][$old] = $have[$row[$key]];
        }
    }
    $already = [];
    foreach (rows($db, 'subscriptions', $id) as $row) {
        $already[$row['name'] . '|' . $row['price'] . '|' . $row['next_payment']] = (int) $row['id'];
    }
    $links = ['category_id' => 'categories', 'payment_method_id' => 'payment_methods', 'currency_id' => 'currencies',
        'payer_user_id' => 'household', 'folder_id' => 'folders'];
    $back = 0;
    foreach ($data['subscriptions'] ?? [] as $row) {
        $old = (int) $row['id'];
        $same = $row['name'] . '|' . $row['price'] . '|' . $row['next_payment'];
        if (isset($already[$same])) {  // put back already, by an earlier try
            $map['subscriptions'][$old] = $already[$same];
            continue;
        }
        unset($row['id'], $row['replacement_subscription_id']);
        $row['user_id'] = $id;
        foreach ($links as $column => $table) {
            if (array_key_exists($column, $row) && $row[$column] !== null) {
                $row[$column] = $map[$table][(int) $row[$column]] ?? null;
            }
        }
        $map['subscriptions'][$old] = insert($db, 'subscriptions', $row);
        $back++;
    }
    foreach ($data['subscriptions'] ?? [] as $row) {
        if (!empty($row['replacement_subscription_id']) && isset($map['subscriptions'][(int) $row['replacement_subscription_id']])) {
            $db->prepare('UPDATE subscriptions SET replacement_subscription_id = ? WHERE id = ?')
                ->execute([$map['subscriptions'][(int) $row['replacement_subscription_id']], $map['subscriptions'][(int) $row['id']]]);
        }
    }
    foreach (['subscription_payers' => ['payer_id', 'household'], 'subscription_categories' => ['category_id', 'categories']] as $table => [$column, $from]) {
        foreach ($data[$table] ?? [] as $row) {
            $subscription = $map['subscriptions'][(int) $row['subscription_id']] ?? null;
            $other = $map[$from][(int) $row[$column]] ?? null;
            if ($subscription && $other) {
                $db->prepare("INSERT OR IGNORE INTO $table (subscription_id, $column) VALUES (?, ?)")->execute([$subscription, $other]);
            }
        }
    }
    foreach (['settings', 'custom_colors'] as $table) {
        foreach ($data[$table] ?? [] as $row) {
            $db->prepare("DELETE FROM \"$table\" WHERE user_id = ?")->execute([$id]);
            $row['user_id'] = $id;
            insert($db, $table, $row);
        }
    }
    $profile = $data['profile'] ?? [];
    if (isset($profile['main_currency'])) {
        $profile['main_currency'] = $map['currencies'][(int) $profile['main_currency']] ?? $user['main_currency'];
    }
    foreach (array_intersect_key($profile, array_flip(PROFILE)) as $column => $value) {
        $db->prepare("UPDATE user SET \"$column\" = ? WHERE id = ?")->execute([$value, $id]);
    }
    $db->commit();
    foreach ($data['logos'] ?? [] as $name => $content) {
        if (basename($name) === $name && !is_file(LOGOS . $name)) {
            file_put_contents(LOGOS . $name, base64_decode($content));
        }
    }
    echo 'MU3LAB_OUTPUT count=' . count($map['subscriptions'] ?? []) . "\n";
} elseif ($step === 'delete') {
    if (!$user) {
        echo "MU3LAB_OUTPUT none=yes\n";
        exit(0);
    }
    $id = (int) $user['id'];
    $theirs = rows($db, 'subscriptions', $id);
    $db->beginTransaction();
    $ids = array_map(fn($row) => (int) $row['id'], $theirs);
    if ($ids) {
        foreach (['subscription_payers', 'subscription_categories'] as $table) {
            $db->exec("DELETE FROM $table WHERE subscription_id IN (" . implode(',', $ids) . ')');
        }
    }
    foreach (tables_with_user($db) as $table) {
        $db->prepare("DELETE FROM \"$table\" WHERE user_id = ?")->execute([$id]);
    }
    $db->prepare('DELETE FROM user WHERE id = ?')->execute([$id]);
    $db->commit();
    // Their logos, unless someone else's subscription uses the same file.
    foreach ($theirs as $row) {
        $logo = basename((string) $row['logo']);
        $used = $db->prepare('SELECT count(*) FROM subscriptions WHERE logo = ?');
        $used->execute([$logo]);
        if ($logo !== '' && !$used->fetchColumn() && is_file(LOGOS . $logo)) {
            unlink(LOGOS . $logo);
        }
    }
    echo 'MU3LAB_OUTPUT deleted=' . count($ids) . "\n";
} else {
    throw new RuntimeException('unknown step');
}
