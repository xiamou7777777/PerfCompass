// Preserve notices from installed dependencies in the distributable, without running install scripts.
import {readdir,readFile,mkdir,writeFile} from 'node:fs/promises';
import {join,resolve} from 'node:path';
const root=resolve('node_modules'), packages=[];
for(const dir of await readdir(root,{withFileTypes:true})){
  if(!dir.isDirectory() || dir.name.startsWith('.'))continue;
  if(dir.name.startsWith('@'))for(const item of await readdir(join(root,dir.name),{withFileTypes:true})){if(item.isDirectory())packages.push(join(root,dir.name,item.name));}
  else packages.push(join(root,dir.name));
}
let output='PerfDog Univer Workbench — Third-party licenses\n\nUniver: https://github.com/dream-num/univer (Apache-2.0)\nThis bundle includes only open-source presets; no commercial conversion service.\n\n';
let count=0;
for(const dir of packages.sort()){
  let p;try{p=JSON.parse(await readFile(join(dir,'package.json'),'utf8'));}catch{continue;}
  output+='\n'+'='.repeat(72)+'\n'+p.name+'@'+p.version+'\nDeclared license: '+(typeof p.license==='string'?p.license:JSON.stringify(p.license||'see upstream'))+'\n';
  const files=(await readdir(dir)).filter(x=>/^(licen[cs]e|copying|notice)([.-]|$)/i.test(x));
  for(const file of files){try{output+='\n--- '+file+' ---\n'+await readFile(join(dir,file),'utf8')+'\n';}catch{}}
  count++;
}
await mkdir('public',{recursive:true});await writeFile('public/THIRD_PARTY_NOTICES.txt',output,'utf8');
console.log('Collected license notices for '+count+' dependencies.');
