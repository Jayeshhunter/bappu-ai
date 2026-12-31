const vscode = require('vscode');
const fs = require('node:fs/promises');
const path = require('node:path');

async function activate() {
    const root = process.env.BAPPU_DEMO_WORKSPACE;
    const result = process.env.BAPPU_DEMO_RECEIPT;
    if (!root || !result) return;
    const folders = vscode.workspace.workspaceFolders;

    let receipt;
    try {
        if (folders?.length !== 1 ||
            (await fs.realpath(folders[0].uri.fsPath)).toLowerCase() !== (await fs.realpath(root)).toLowerCase()) {
            throw new Error('The active VS Code workspace does not match the disposable workspace');
        }
        const uri = vscode.Uri.file(path.join(root, 'index.html'));
        const program = process.env.BAPPU_DEMO_PROGRAM;
        if (!program) throw new Error('Missing fixture source');
        const create = new vscode.WorkspaceEdit();
        create.createFile(uri, {overwrite: false, ignoreIfExists: false});
        if (!await vscode.workspace.applyEdit(create)) throw new Error('VS Code did not create the document');
        const doc = await vscode.workspace.openTextDocument(uri);
        if (doc.getText()) throw new Error('Expected a new empty document');
        await vscode.window.showTextDocument(doc);
        const write = new vscode.WorkspaceEdit();
        write.insert(uri, new vscode.Position(0, 0), program);
        if (!await vscode.workspace.applyEdit(write) || !await doc.save()) {
            throw new Error('VS Code did not save the document');
        }
        receipt = {ok: true, editor: 'VS Code', version: vscode.version, document: uri.fsPath};
    } catch (error) {
        receipt = {ok: false, error: String(error.message).slice(0, 240)};
    }
    try {
        const temporary = result + '.tmp';
        await fs.writeFile(temporary, JSON.stringify(receipt), {flag: 'wx'});
        await fs.rename(temporary, result);
    } finally {
        await vscode.commands.executeCommand('workbench.action.closeWindow');
    }
}
module.exports = {activate};
