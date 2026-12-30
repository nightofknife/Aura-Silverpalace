// Render nine synchronized views from the actual inspection page. No server.
const {pathToFileURL}=require('node:url');
const path=require('node:path'),fs=require('node:fs');
const {chromium}=require(process.env.PW_CORE||'playwright');
const assert=require('node:assert/strict');

(async()=>{
    const [source,target]=process.argv.slice(2);
    assert(source && target,'Usage: node blocks_sheet.cjs blocks.html sheet.png');
    const browser=await chromium.launch({executablePath:process.env.PW_EXE,headless:true});
    try{
        const p=await browser.newPage({viewport:{width:1380,height:835},offline:true,reducedMotion:'reduce'});
        const errors=[];
        p.on('pageerror',e=>errors.push(e.message));
        p.on('request',q=>{if(!q.url().startsWith('file:'))errors.push(q.url())});
        await p.goto(pathToFileURL(path.resolve(source)).href);
        await p.waitForSelector('#loading',{state:'hidden'});
        for(let i=0;i<3;i++){
            await p.locator('#trialSites button').nth(i).click();
            const center=await p.evaluate(()=>[cx,cy,scale]);
            for(let k=0;k<=3;k++){
                await p.locator('#trialDensity button').nth(k).click();
                assert.deepEqual(await p.evaluate(()=>[cx,cy,scale]),center);
                const expected=await p.evaluate(([i,k])=>meta.blocks.sites[i].levels[k].coverage.toFixed(1)+'%',[i,k]);
                assert.equal(await p.locator('#trialStats b').textContent(),expected);
            }
            const [x,y]=await p.evaluate(i=>{
                const line=meta.blocks.sites[i].paths[0].stem.line;
                const [x,y]=line[Math.floor(line.length*.5)];
                return [screenX(x),screenY(y)];
            },i);
            await p.locator('#ink').click({position:{x,y}});
            assert((await p.locator('#content').textContent()).includes('双向通过'));
            await p.locator('#dismiss').click();
        }
        const png=await p.evaluate(()=>{
            const output=document.createElement('canvas'), c=output.getContext('2d');
            const width=1760, pad=32, gutter=16, w=(width-2*pad-2*gutter)/3;
            const heights=[298,425,513],height=105+heights.reduce((a,b)=>a+b+99,0)+55;
            output.width=width;output.height=height;
            c.fillStyle='#f2f6f6';c.fillRect(0,0,width,height);
            function label(title,x,y,size,color='#183944',weight=500,side='left'){
                c.font=weight+' '+size+'px "Segoe UI","Microsoft YaHei UI",sans-serif';
                c.textAlign=side;c.fillStyle=color;c.fillText(title,x,y);
            }
            label('白银之城   /   二级主干道密度对照',pad,56,33,'#143540',650);
            label('同一行使用相同位置和比例。百分比为 10 米内可接入路网的地面样点比例。',pad,88,18,'#4e6872');
            let lx=1030;
            for(const [title,col] of [['一级步道',colors.main],['路口转向',colors.turn],['过街线',colors.cross],['二级通路','#7341c2']]){
                c.fillStyle=col;c.fillRect(lx,49,43,5);label(title,lx+54,58,19);lx+=177;
            }
            let top=105;
            for(const [i,site] of meta.blocks.sites.entries()){
                const h=heights[i];
                label('0'+(i+1)+'   '+site.name+'   /   '+site.zone,pad,top+33,22,'#163946',650);
                label('一级路网覆盖率  '+site.levels[0].coverage.toFixed(1)+'%',width-pad,top+32,18,'#4e6872',500,'right');
                top+=48;
                W=w;H=h;dpr=1;canvas.width=W;canvas.height=H;overlay.width=W;overlay.height=H;
                study.open('#block='+(i+1)+'&density=1');
                fit(site.box,true,16);
                for(let k=1;k<=3;k++){
                    document.querySelectorAll('#trialDensity button')[k].click();
                    draw();
                    const x=pad+(k-1)*(w+gutter),m=site.levels[k];
                    c.fillStyle='white';c.fillRect(x,top,w,h+43);
                    c.drawImage(canvas,x,top+43);
                    label(['','疏','中','密'][k]+'档',x+16,top+29,20,'#006b60',650);
                    label(m.branches+' 条通路   ·   '+Math.round(m.length/100)+' 米',x+99,top+28,18,'#4e6872');
                    label(m.coverage.toFixed(1)+'%',x+w-16,top+29,22,'#183944',650,'right');
                }
                top+=h+51;
            }
            label('SP_OW_Main   /   V9   /   R3.1',pad,top+28,17,'#4e6872');
            label('仅统计样区内的连通地面，已扣除沿街 4.2 米范围。长度包含转向，双向曲线计一次。',width-pad,top+28,17,'#4e6872',500,'right');
            return output.toDataURL('image/png').split(',')[1];
        });
        assert.deepEqual(errors,[]);
        fs.writeFileSync(target,Buffer.from(png,'base64'));
        console.log(JSON.stringify({siteCount:3,views:12,errors,sha:await p.evaluate(()=>meta.block_sha)}));
    }finally{await browser.close()}
})()
