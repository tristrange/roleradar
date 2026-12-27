/**
 * M07B application workspace (task 12) — named exports.
 *
 * Task 14 binds the real slots and the task-10 document helper:
 *
 *   const Workspace = createWorkspaceController(documents); // DocumentExport
 *   <Workspace client={client} navigation={navigation} root={root} slots={slots} />
 *
 * `WorkspaceController` is the named inner component; it additionally takes
 * the `documents` dependency (and optional test/host hooks) directly.
 * `createApplicationClient` lives in `../client`.
 */

export { WorkspaceController, createWorkspaceController } from "./WorkspaceController";
export type { WorkspaceControllerInnerProps } from "./WorkspaceController";
export { createApplicationWorkspaceHost } from "./host";
