import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
const source=fs.readFileSync(new URL('../../composables/useErrorMessage.ts',import.meta.url),'utf8');
const sandbox={exports:{},useI18n:()=>({t:key=>key,te:()=>false})};
vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,sandbox);
const {getErrorMessage}=sandbox.exports.useErrorMessage();
const message=getErrorMessage({data:{detail:[{loc:['body','limit'],msg:'Must be at most 100',input:'private value'},{loc:['body','order_by'],msg:'Unsupported sort'}]}});
assert.match(message,/limit.*100/);assert.match(message,/order_by.*Unsupported sort/);assert.ok(!message.includes('private value'));
assert.equal(getErrorMessage({data:{detail:'Permission denied'}}),'Permission denied');
assert.equal(getErrorMessage({data:{detail:[null,{}]}}),'errors.generic');
console.log('PASS: validation details retain actionable fields without echoing inputs; string and generic fallbacks preserved');
// The three shapes a refusal can have, through the one formatter every page uses: a validator's own
// sentence without the library's prefix, an AppError in the reader's language, and never "[object Object]".
assert.equal(getErrorMessage({data:{detail:[{loc:['body'],msg:'Value error, Project name is too long'}]}}),'Project name is too long');
assert.equal(getErrorMessage({data:{detail:[{loc:['body','name'],msg:'Value error, Project name is too long'}]}}),'name: Project name is too long');
assert.equal(getErrorMessage({data:{detail:[null,{}]}},'Request failed'),'Request failed');
const localizedSandbox={exports:{},useI18n:()=>({t:key=>`localized ${key}`,te:key=>key==='errors.project_locked'})};
vm.runInNewContext(ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,localizedSandbox);
assert.equal(localizedSandbox.exports.useErrorMessage().getErrorMessage({data:{error_code:'project_locked',detail:'English'}}),'localized errors.project_locked');
// No page turns a `detail` into text by itself: a validation answer is a list, which prints as "[object Object]".
const root=new URL('../../',import.meta.url);
const offenders=[];
const walk=dir=>{for(const entry of fs.readdirSync(new URL(dir,root),{withFileTypes:true})){const path=`${dir}${entry.name}`;
  if(entry.isDirectory())walk(`${path}/`);
  else if(/\.(vue|ts)$/.test(entry.name)&&/String\([^()]*data\?\.detail \|\|/.test(fs.readFileSync(new URL(path,root),'utf8')))offenders.push(path);}};
for(const dir of ['pages/','components/','layouts/','composables/'])walk(dir);
assert.deepEqual(offenders,[],'use getErrorMessage from useErrorMessage');
