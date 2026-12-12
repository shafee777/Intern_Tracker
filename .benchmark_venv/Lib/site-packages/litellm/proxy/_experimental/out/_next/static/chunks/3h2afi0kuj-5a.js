(globalThis.TURBOPACK||(globalThis.TURBOPACK=[])).push(["object"==typeof document?document.currentScript:void 0,972520,e=>{"use strict";let s=(0,e.i(475254).f)("arrow-right",[["path",{d:"M5 12h14",key:"1ays0h"}],["path",{d:"m12 5 7 7-7 7",key:"xquz4c"}]]);e.s(["f",0,s],972520)},411929,e=>{"use strict";var s=e.i(843476),t=e.i(271645),r=e.i(414971),a=e.i(345771),n=e.i(322831),o=e.i(972520),i=e.i(174886),l=e.i(519455),m=e.i(515288),u=e.i(624687),c=e.i(571303),f=e.i(602869),d=e.i(417385);let p=({accessToken:e})=>{let{t:p}=(0,n.f)(),[x,h]=(0,t.useState)(`{
  "model": "openai/gpt-4o",
  "messages": [
    {
      "role": "system",
      "content": "You are a helpful assistant."
    },
    {
      "role": "user",
      "content": "Explain quantum computing in simple terms"
    }
  ],
  "temperature": 0.7,
  "max_tokens": 500,
  "stream": true
}`),[q,g]=(0,t.useState)(""),[j,R]=(0,t.useState)(!1),y=async()=>{R(!0);try{let a;try{a=JSON.parse(x)}catch(e){d.f.fromError(p("transformRequest.transformRequestPanel.toasts.invalidJson")),R(!1);return}let n={call_type:"completion",request_body:a};if(!e){d.f.fromError(p("transformRequest.transformRequestPanel.toasts.noAccessToken")),R(!1);return}let o=await (0,f.DU)(e,n);if(o.raw_request_api_base&&o.raw_request_body){var s,t,r;let e,a,n=(s=o.raw_request_api_base,t=o.raw_request_body,r=o.raw_request_headers||{},e=JSON.stringify(t,null,2).split("\n").map(e=>`  ${e}`).join("\n"),a=Object.entries(r).map(([e,s])=>`-H '${e}: ${s}'`).join(" \\\n  "),`curl -X POST \\
  ${s} \\
  ${a?`${a} \\
  `:""}-H 'Content-Type: application/json' \\
  -d '{
${e}
  }'`);g(n),d.f.success(p("transformRequest.transformRequestPanel.toasts.transformed"))}else{let e="string"==typeof o?o:JSON.stringify(o);g(e),d.f.info(p("transformRequest.transformRequestPanel.toasts.unexpectedFormat"))}}catch(e){console.error("Error transforming request:",e),d.f.fromError(p("transformRequest.transformRequestPanel.toasts.failed"))}finally{R(!1)}};return(0,s.jsxs)("div",{className:"p-2",children:[(0,s.jsx)("h1",{className:"text-lg font-medium text-foreground",children:r.f.playground}),(0,s.jsx)("p",{className:"text-sm text-muted-foreground",children:p("transformRequest.transformRequestPanel.description")}),(0,s.jsxs)("div",{className:"mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2",children:[(0,s.jsxs)(m.N,{children:[(0,s.jsxs)(m.Y,{children:[(0,s.jsx)(m.v,{className:"text-2xl font-bold",children:p("transformRequest.transformRequestPanel.original.title")}),(0,s.jsx)(m.u,{children:p("transformRequest.transformRequestPanel.original.description")})]}),(0,s.jsx)(m.O,{children:(0,s.jsx)(u.f,{className:"h-72 resize-none p-4 font-mono text-sm field-sizing-fixed",value:x,onChange:e=>h(e.target.value),onKeyDown:e=>{(e.metaKey||e.ctrlKey)&&"Enter"===e.key&&(e.preventDefault(),y())},placeholder:p("transformRequest.transformRequestPanel.original.placeholder")})}),(0,s.jsx)(m.S,{className:"justify-end",children:(0,s.jsxs)(l.K,{onClick:y,disabled:j,children:[(0,s.jsx)("span",{children:p("transformRequest.transformRequestPanel.original.transform")}),j?(0,s.jsx)(c.f,{className:"size-4"}):(0,s.jsx)(o.f,{})]})})]}),(0,s.jsxs)(m.N,{children:[(0,s.jsxs)(m.Y,{children:[(0,s.jsx)(m.v,{className:"text-2xl font-bold",children:p("transformRequest.transformRequestPanel.transformed.title")}),(0,s.jsx)(m.u,{children:p("transformRequest.transformRequestPanel.transformed.description")}),(0,s.jsx)("p",{className:"mt-2 text-xs text-muted-foreground",children:p("transformRequest.transformRequestPanel.transformed.sensitiveHeaders")})]}),(0,s.jsx)(m.O,{children:(0,s.jsxs)("div",{className:"relative rounded-md bg-muted",children:[(0,s.jsx)("pre",{className:"h-72 overflow-auto p-4 font-mono text-sm",children:q||`curl -X POST \\
  https://api.openai.com/v1/chat/completions \\
  -H 'Authorization: Bearer sk-xxx' \\
  -H 'Content-Type: application/json' \\
  -d '{
  "model": "gpt-4",
  "messages": [
    {
      "role": "system",
      "content": "You are a helpful assistant."
    }
  ],
  "temperature": 0.7
  }'`}),(0,s.jsx)(l.K,{variant:"ghost",size:"icon-sm","aria-label":p("transformRequest.transformRequestPanel.transformed.copy"),className:"absolute top-2 right-2",onClick:()=>{navigator.clipboard.writeText(q||""),d.f.success(p("transformRequest.transformRequestPanel.toasts.copied"))},children:(0,s.jsx)(i.f,{})})]})})]})]}),(0,s.jsx)("div",{className:"mt-4 text-right",children:(0,s.jsx)("p",{className:"text-sm text-muted-foreground",children:(0,s.jsx)(a.f,{i18nKey:"transformRequest.transformRequestPanel.fileIssue",components:{issues:(0,s.jsx)("a",{className:"underline underline-offset-4",href:"https://github.com/BerriAI/litellm/issues",target:"_blank",rel:"noopener noreferrer"})}})})})]})};var x=e.i(135214);e.s(["default",0,function(){let{accessToken:e}=(0,x.f)();return(0,s.jsx)(p,{accessToken:e})}],411929)}]);