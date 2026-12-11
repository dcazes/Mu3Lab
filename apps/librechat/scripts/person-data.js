// One person's LibreChat for leaving for good (apps/librechat/hooks.py), Node on stdin in the api
// container, with LibreChat's own models: their conversations with every message, their presets,
// conversation tags and memories, as JSON in uploads/mu3lab-exports.
//   exists <email> | export <email> | import <email> <file> | clean <file>
//   delete <email>  every record of theirs in every LibreChat model, their uploads, then the account
// (LibreChat's own config/delete-user.js needs Redis, or every LibreChat process stopped, which
// Mu3Lab's LibreChat doesn't have; someone removed can't be chatting, so this is safe).
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
process.chdir('/app');
const mongoose = require('mongoose');
require('module-alias')({ base: path.resolve('/app/api') });
const { createModels } = require('@librechat/data-schemas');
const { connectDb } = require('~/db/connect');
const models = createModels(mongoose);
const OWNERS = ['user', 'userId', 'author', 'createdBy'];
const { User, Conversation, Message, Preset, ConversationTag, MemoryEntry } = models;

const PASSING = '/app/uploads/mu3lab-exports';
const [step, email = '', name = ''] = process.argv.slice(2);
// What each kind of record is known by within one person's account, so a repeat adds nothing.
const KINDS = {
  conversations: [Conversation, ['conversationId']],
  messages: [Message, ['messageId']],
  presets: [Preset, ['presetId']],
  tags: [ConversationTag, ['tag']],
  memories: [MemoryEntry, ['key']],
};

function out(key, value) {
  console.log(`MU3LAB_OUTPUT ${key}=${value}`);
}
function safe(file) {
  if (!/^[\w.-]+\.json$/.test(file || '')) throw new Error('unexpected file');
  return path.join(PASSING, file);
}

async function main() {
  await connectDb();
  const user = email ? await User.findOne({ email: email.trim().toLowerCase() }).lean() : null;
  const id = user ? user._id.toString() : '';
  if (step === 'exists') {
    out('exists', user ? 'yes' : 'no');
  } else if (step === 'export') {
    if (!user) return out('none', 'yes');
    const data = {};
    for (const [kind, [Model]] of Object.entries(KINDS)) {
      const field = Model.schema.path('user') ? 'user' : 'userId';
      data[kind] = await Model.find({ [field]: Model.schema.path(field).instance === 'ObjectId' ? user._id : id }).lean();
    }
    fs.mkdirSync(PASSING, { recursive: true });
    const file = `${crypto.randomBytes(8).toString('hex')}.json`;
    fs.writeFileSync(safe(file), JSON.stringify(data));
    out('file', file);
    out('count', data.conversations.length);
  } else if (step === 'import') {
    if (!user) throw new Error("NOT_YET they haven't opened LibreChat yet");
    const data = JSON.parse(fs.readFileSync(safe(name), 'utf8'));
    for (const [kind, [Model, keys]] of Object.entries(KINDS)) {
      const field = Model.schema.path('user') ? 'user' : 'userId';
      const owner = Model.schema.path(field).instance === 'ObjectId' ? user._id : id;
      for (const record of data[kind] || []) {
        const match = { [field]: owner };
        for (const key of keys) match[key] = record[key];
        if (await Model.exists(match)) continue; // put back by an earlier try
        const { _id, __v, ...rest } = record;
        // A new document of the model casts dates back from text; its own dates are kept.
        await new Model({ ...rest, [field]: owner }).save({ validateBeforeSave: false, timestamps: false });
      }
    }
    fs.rmSync(safe(name), { force: true });
    out('count', await Conversation.countDocuments({ user: id }));
  } else if (step === 'delete') {
    if (!user) return out('none', 'yes');
    let removed = 0;
    for (const [modelName, Model] of Object.entries(models)) {
      if (modelName === 'User') continue;
      for (const field of OWNERS) {
        const kind = Model.schema.path(field);
        if (!kind) continue;
        const owner = kind.instance === 'ObjectId' ? user._id : id;
        removed += (await Model.deleteMany({ [field]: owner })).deletedCount || 0;
      }
    }
    for (const folder of ['/app/uploads', '/app/client/public/images']) {
      fs.rmSync(path.join(folder, id), { recursive: true, force: true });
    }
    await User.deleteOne({ _id: user._id });
    out('deleted', removed);
  } else if (step === 'clean') {
    fs.rmSync(safe(email), { force: true });
    out('cleaned', 'yes');
  } else {
    throw new Error('unknown step');
  }
}

main()
  .then(() => mongoose.disconnect())
  .then(() => process.exit(0))
  .catch((error) => {
    console.log('MU3LAB_ERROR ' + String((error && error.message) || error).replace(/\n/g, ' '));
    process.exit(1);
  });
