// Changes overseerr-mcp while the image is built (Dockerfile), so looking and changing are separate tools:
// chat asks before any tool that can change something. Each change must fit exactly once, or the build stops.
"use strict";

const fs = require("node:fs");

const FILE = "/app/build/index.js";
const LIST = `{
                    name: 'list_media_requests',
                    description: 'List film and show requests, newest first, and where each one is. Changes nothing.',
                    inputSchema: {
                        type: 'object',
                        properties: {
                            filter: {
                                type: 'string',
                                enum: ['all', 'pending', 'approved', 'available', 'processing', 'unavailable', 'failed'],
                                default: 'all',
                            },
                            take: { type: 'number', description: 'How many to list', default: 20 },
                            skip: { type: 'number', description: 'How many to leave out first', default: 0 },
                        },
                    },
                },
                `;
const CHANGES = [
  // Searching can place requests on its own when asked to; not here.
  ["const autoRequest = args.autoRequest || false;", "const autoRequest = false;"],
  // manage_media_requests also approves, declines and deletes, so listing gets a tool of its own.
  ["{\n                    name: 'search_media',", (found) => LIST + found],
  [
    "case 'search_media':\n",
    (found) =>
      "case 'list_media_requests':\n" +
      "                        return await this.handleListRequests({ ...request.params.arguments, action: 'list' });\n" +
      "                    " +
      found,
  ],
];

let code = fs.readFileSync(FILE, "utf8");
for (const [from, to] of CHANGES) {
  if (code.split(from).length !== 2) {
    throw new Error(`overseerr-mcp has changed, look at this again: ${from}`);
  }
  code = code.replace(from, to);
}
fs.writeFileSync(FILE, code);
