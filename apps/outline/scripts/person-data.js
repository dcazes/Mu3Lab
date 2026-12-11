// One person's Outline for leaving for good (apps/outline/hooks.py), run in the Outline container:
// node - <step> <email>. "key" prints a short-lived "Mu3Lab export" API key for them (NOT_YET when
// they have no account yet; "--admin" for the email is the workspace's first administrator),
// "unkey" removes it, and "private" lists their account and the private collections they made, for
// the hooks to delete through Outline's API (which records each deletion properly).
"use strict";

process.chdir("/opt/outline");
const { sequelize } = require("/opt/outline/build/server/storage/database");
const { ApiKey, Collection, User } = require("/opt/outline/build/server/models");

const NAME = "Mu3Lab export";

async function main() {
  const step = String(process.argv[2] || "");
  const email = String(process.argv[3] || "").trim().toLowerCase();
  if (!email) throw new Error("the person's email is missing");
  const user =
    email === "--admin"
      ? await User.findOne({ where: { role: "admin", suspendedAt: null }, order: [["createdAt", "ASC"]] })
      : await User.findOne({ where: { email } });
  if (step === "key") {
    if (!user) throw new Error("NOT_YET they haven't opened Outline yet");
    await ApiKey.destroy({ where: { userId: user.id, name: NAME } });
    const key = await ApiKey.create({ name: NAME, userId: user.id });
    console.log("MU3LAB_OUTPUT api_key=" + key.value);
  } else if (step === "unkey") {
    const removed = user ? await ApiKey.destroy({ where: { userId: user.id, name: NAME } }) : 0;
    console.log("MU3LAB_OUTPUT removed=" + removed);
  } else if (step === "private") {
    if (!user) {
      console.log("MU3LAB_OUTPUT none=yes");
      return;
    }
    // Private collections (no workspace-wide permission) that they made.
    const own = await Collection.findAll({ where: { createdById: user.id, permission: null } });
    console.log("MU3LAB_OUTPUT user=" + user.id);
    console.log("MU3LAB_OUTPUT collections=" + own.map((item) => item.id).join(","));
  } else {
    throw new Error("unknown step");
  }
}

main()
  .then(() => sequelize.close())
  .then(() => process.exit(0))
  .catch((error) => {
    console.log("MU3LAB_ERROR " + String((error && error.message) || error).replace(/\n/g, " "));
    process.exit(1);
  });
