// One person's Outline for leaving for good (apps/outline/hooks.py), run in the Outline container:
// node - <step> <email>. "key" prints a short-lived "Mu3Lab export" API key for them (NOT_YET when
// they have no account yet), "unkey" removes it, and "delete" deletes their private collections,
// the documents they wrote there and their account.
"use strict";

process.chdir("/opt/outline");
const { sequelize } = require("/opt/outline/build/server/storage/database");
const { ApiKey, Collection, Document, User } = require("/opt/outline/build/server/models");

const NAME = "Mu3Lab export";

async function main() {
  const step = String(process.argv[2] || "");
  const email = String(process.argv[3] || "").trim().toLowerCase();
  if (!email) throw new Error("the person's email is missing");
  const user = await User.findOne({ where: { email } });
  if (step === "key") {
    if (!user) throw new Error("NOT_YET they haven't opened Outline yet");
    await ApiKey.destroy({ where: { userId: user.id, name: NAME } });
    const key = await ApiKey.create({ name: NAME, userId: user.id });
    console.log("MU3LAB_OUTPUT api_key=" + key.value);
  } else if (step === "unkey") {
    const removed = user ? await ApiKey.destroy({ where: { userId: user.id, name: NAME } }) : 0;
    console.log("MU3LAB_OUTPUT removed=" + removed);
  } else if (step === "delete") {
    if (!user) {
      console.log("MU3LAB_OUTPUT none=yes");
      return;
    }
    // Private collections (no workspace-wide permission) that they made, and everything in them.
    const own = await Collection.findAll({ where: { createdById: user.id, permission: null } });
    for (const collection of own) {
      await Document.destroy({ where: { collectionId: collection.id } });
      await collection.destroy();
    }
    await ApiKey.destroy({ where: { userId: user.id } });
    await user.destroy();
    console.log("MU3LAB_OUTPUT deleted=" + own.length);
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
