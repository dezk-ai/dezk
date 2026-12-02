import {test, expect, Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';

const root = resolve(import.meta.dirname, '../..');
const vendor = resolve(root, '.artifacts/desktop-client/noVNC-1.7.0');

// Real pinned noVNC and renderer, with a synthetic delayed RFB peer.
// No guest, account credentials, model, or external website is used.
async function desktop(page: Page, size: number, viewOnly = false) {
  await page.setViewportSize({width: size + 40, height: size * .75 + 40});
  await page.route('https://pointer.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith('/desktop/vendor/')) return route.fulfill({contentType: 'text/javascript',
      body: readFileSync(resolve(vendor, path.slice('/desktop/vendor/'.length)))});
    if (path.endsWith('/desktop.js') || path.endsWith('/desktop.css')) return route.fulfill({
      contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css',
      body: readFileSync(resolve(root, 'tenancy/static/tenancy', path.split('/').pop()!))});
    if (path === '/frame') return route.fulfill({contentType: 'text/html', body: `<!doctype html>
      <link rel="stylesheet" href="/desktop.css"><div id="screen"></div>
      <script type="module" src="/desktop.js"></script>`});
    return route.fulfill({contentType: 'text/html', body: `<!doctype html><iframe id="desktop"
      sandbox="allow-scripts" src="/frame" style="width:${size}px;height:${size * .75}px;border:0"></iframe>
      <script>
      window.observation={pointer:[],keys:[],pasteEvents:0,requests:0,ready:false,displayBytes:0};
      const frame=document.querySelector('iframe'); let stage=0, port;
      const send=bytes=>{observation.displayBytes+=bytes.length;port.postMessage({type:'display',bytes:bytes.buffer},[bytes.buffer]);};
      window.addEventListener('message',event=>{
        if(event.source!==frame.contentWindow||event.data.type!=='desktop-frame-ready')return;
        const channel=new MessageChannel();port=channel.port1;
        frame.contentWindow.postMessage({type:'desktop-channel',view_only:${viewOnly}},'*',[channel.port2]);
        port.onmessage=event=>{
          const data=event.data;
          if(data.type==='initialized'){port.postMessage({type:'open'});send(new TextEncoder().encode('RFB 003.008\\n'));}
          if(data.type==='ready')observation.ready=true;
          if(data.type==='paste-text')observation.pasteEvents++;
          if(data.type!=='input')return;
          const bytes=new Uint8Array(data.bytes),view=new DataView(data.bytes);
          if(stage===0){stage++;send(new Uint8Array([1,1]));return;}
          if(stage===1){stage++;send(new Uint8Array(4));return;}
          if(stage===2){
            stage++;const name=new TextEncoder().encode(${JSON.stringify('Workspace desktop')});
            const init=new Uint8Array(24+name.length),v=new DataView(init.buffer);
            v.setUint16(0,1024);v.setUint16(2,768);init.set([32,24,0,1,0,255,0,255,0,255,0,8,16],4);
            v.setUint32(20,name.length);init.set(name,24);send(init);return;
          }
          for(let offset=0;offset<bytes.length;){
            const kind=bytes[offset];let length;
            if(kind===0)length=20;
            else if(kind===2)length=4+view.getUint16(offset+2)*4;
            else if(kind===3){length=10;observation.requests++;}
            else if(kind===4){length=8;observation.keys.push(bytes[offset+1]);}
            else if(kind===5){length=6;observation.pointer.push({buttons:bytes[offset+1],x:view.getUint16(offset+2),y:view.getUint16(offset+4)});}
            else throw new Error('Unexpected client message '+kind);
            offset+=length;
          }
        };
      });
      // The display stays stalled until the test explicitly releases one update.
      window.remotePointer=(x,y)=>port.postMessage({type:'pointer-position',x,y});
      window.pasteText=text=>port.postMessage({type:'paste',text});
      window.cursor=(hidden=false)=>{
        const width=hidden?0:9,height=hidden?0:2;
        const update=new Uint8Array(16+width*height*4+Math.ceil(width/8)*height),v=new DataView(update.buffer);
        update[3]=1;v.setUint16(4,hidden?0:8);v.setUint16(6,hidden?0:1);
        v.setUint16(8,width);v.setUint16(10,height);v.setInt32(12,-239);
        update.fill(255,16);send(update);
      };
      window.paint=()=>{const update=new Uint8Array(20);update[3]=1;new DataView(update.buffer).setUint16(8,1);
        new DataView(update.buffer).setUint16(10,1);update.set([255,255,255,0],16);send(update);};
      </script>`});
  });
  await page.goto('https://pointer.test/');
  await expect.poll(() => page.evaluate(() => (window as any).observation.ready)).toBe(true);
  return page.frameLocator('#desktop').locator('canvas');
}

test('watch-only renderer rejects native paste and explicit clipboard commands', async ({page}) => {
  const canvas = await desktop(page, 800, true);
  await canvas.evaluate(element => {
    const data = new DataTransfer(); data.setData('text/plain', 'Synthetic clipboard');
    element.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
  });
  await page.evaluate(() => (window as any).pasteText('Synthetic clipboard'));
  // A following display acknowledgement drains the earlier channel command.
  await page.evaluate(() => (window as any).paint());
  await expect.poll(() => canvas.evaluate(element => Array.from((element as HTMLCanvasElement).getContext('2d')!.getImageData(0,0,1,1).data)))
    .toEqual([255,255,255,255]);
  expect(await page.evaluate(() => (window as any).observation.keys)).toEqual([]);
  expect(await page.evaluate(() => (window as any).observation.pasteEvents)).toBe(0);
});

for (const size of [512, 800]) {
  test(`scaled pointer input keeps its coordinates and button order with a delayed frame at width ${size}`, async ({page}) => {
    const canvas = await desktop(page, size);
    await expect(canvas).toHaveCSS('cursor', 'none');
    const before = await page.evaluate(() => (window as any).observation.displayBytes);
    const box = (await canvas.boundingBox())!;
    await page.mouse.move(box.x + box.width / 4, box.y + box.height / 4);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * .75, box.y + box.height * .75, {steps: 5});
    await page.mouse.up();
    await page.mouse.wheel(0, 100);
    await expect.poll(() => page.evaluate(() => (window as any).observation.pointer.some(
      (p: any) => p.buttons === 0 && p.x === 768 && p.y === 576))).toBe(true);
    const points = await page.evaluate(() => (window as any).observation.pointer);
    expect(points.some((p: any) => p.buttons === 1 && p.x === 256 && p.y === 192)).toBe(true);
    expect(points.some((p: any) => p.buttons === 1 && p.x === 768 && p.y === 576)).toBe(true);
    expect(points.some((p: any) => p.buttons === 0 && p.x === 768 && p.y === 576)).toBe(true);
    expect(points.some((p: any) => (p.buttons & 16) !== 0)).toBe(true);
    // Input functions while the peer has sent no pixel rectangle.
    expect(await page.evaluate(() => (window as any).observation.displayBytes)).toBe(before);
    await expect(canvas).toHaveCSS('cursor', 'none');
    await page.evaluate(() => (window as any).paint());
    await expect.poll(() => canvas.evaluate(e => Array.from((e as HTMLCanvasElement).getContext('2d')!.getImageData(0,0,1,1).data)))
      .toEqual([255,255,255,255]);
    await expect(canvas).toHaveCSS('cursor', 'none');
  });
}

for (const size of [512, 800]) {
  test(`cursor shape is local while screen pixels are stalled at width ${size}`, async ({page}) => {
    const canvas = await desktop(page, size);
    await page.evaluate(() => (window as any).cursor());
    await expect(canvas).toHaveCSS('cursor', /url\(.*\) 8 1, default/);
    const before = await page.evaluate(() => (window as any).observation.displayBytes);
    const box = (await canvas.boundingBox())!;
    await page.mouse.move(box.x + box.width / 4, box.y + box.height / 4);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * .75, box.y + box.height * .75, {steps: 5});
    await page.mouse.up();
    await expect(canvas).toHaveCSS('cursor', /url\(.*\) 8 1, default/);
    await expect.poll(() => page.evaluate(() => (window as any).observation.pointer.some(
      (p: any) => p.buttons === 0 && p.x === 768 && p.y === 576))).toBe(true);
    const points = await page.evaluate(() => (window as any).observation.pointer);
    expect(points.some((p: any) => p.buttons === 1 && p.x === 256 && p.y === 192)).toBe(true);
    expect(points.some((p: any) => p.buttons === 0 && p.x === 768 && p.y === 576)).toBe(true);
    expect(await page.evaluate(() => (window as any).observation.displayBytes)).toBe(before);
    // The cursor shape did not paint into the framebuffer.
    expect(await canvas.evaluate(e => Array.from((e as HTMLCanvasElement).getContext('2d')!.getImageData(0,0,1,1).data)))
      .toEqual([0,0,0,0]);
    await page.evaluate(() => (window as any).cursor(true));
    await expect(canvas).toHaveCSS('cursor', 'none');
  });
}

for (const size of [512, 800]) {
  test(`watch cursor follows sent positions without guest input at width ${size}`, async ({page}) => {
    const canvas = await desktop(page, size, true);
    const overlay = page.frameLocator('#desktop').locator('.watch-cursor');
    await page.evaluate(() => { (window as any).cursor(); (window as any).remotePointer(256,192); });
    await expect(overlay).toBeVisible();
    await expect(canvas).toHaveCSS('cursor', 'none');
    const box = (await canvas.boundingBox())!, initial = (await overlay.boundingBox())!;
    expect(Math.abs(initial.x-box.x-(256-8)*box.width/1024)).toBeLessThan(1);
    expect(Math.abs(initial.y-box.y-(192-1)*box.height/768)).toBeLessThan(1);
    const before = await page.evaluate(() => (window as any).observation.displayBytes);
    await page.mouse.click(box.x+box.width/2,box.y+box.height/2);
    await page.keyboard.press('a');
    await page.mouse.wheel(0,100);
    expect(await page.evaluate(() => (window as any).observation.pointer)).toEqual([]);
    expect(await page.evaluate(() => (window as any).observation.keys)).toEqual([]);
    await page.evaluate(() => (window as any).remotePointer(768,576));
    await expect.poll(async () => (await overlay.boundingBox())!.x).toBeGreaterThan(box.x+box.width/2);
    expect(await page.evaluate(() => (window as any).observation.displayBytes)).toBe(before);
    await page.evaluate(() => (window as any).remotePointer(null,null));
    await expect(overlay).toBeHidden();
    await page.evaluate(() => { (window as any).remotePointer(256,192); (window as any).cursor(true); });
    await expect(overlay).toBeHidden();
  });
}
