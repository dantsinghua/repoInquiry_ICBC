'use strict';
const form=document.querySelector('form'), password=document.querySelector('#repo-password');
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('button'), message=document.querySelector('#login-message');
  if(button.disabled)return;
  button.disabled=true;message.textContent='正在登录…';
  try {
    const response=await fetch('/repo/api/login',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',
      body:JSON.stringify({username:document.querySelector('#repo-username').value.trim(),password:password.value})});
    if(!response.ok)throw new Error(response.status===429?'尝试次数过多，请稍后再试。':'登录失败，请核对账号和密码。');
    location.replace('/repo/');
  }catch(error){message.textContent=error.message;}
  finally {password.value='';button.disabled=false;}
});
