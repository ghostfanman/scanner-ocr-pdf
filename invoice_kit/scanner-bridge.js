// Lokale Scanner-Verbindung. Alle URLs bleiben in der geschützten Sitzung.
const $=id=>document.getElementById(id);
let exporting=false;

async function request(path, data){
  const response=await fetch(path,data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const result=await response.json();
  if(!response.ok)throw new Error(result.error||"Die lokale Verbindung ist fehlgeschlagen.");
  return result;
}
function message(text,ok=true){$("msg").textContent=text;$("msg").className=ok?"ok":"err";}

export async function saveInvoice(data){
  if(exporting)throw new Error("Ein Export wird bereits geprüft.");
  if(!$("reviewed").checked){$("reviewed").focus();throw new Error("Bitte bestätige zuerst, dass du Rechnungsdaten, Positionen und Beträge geprüft hast.");}
  exporting=true;
  $("xml").disabled=true;$("zugferd").disabled=true;
  message("Die Rechnung wird lokal geprüft. Das kann einige Sekunden dauern.");
  try{
    if(data.bytes){
      let binary="";
      for(let i=0;i<data.bytes.length;i+=32768)binary+=String.fromCharCode(...data.bytes.subarray(i,i+32768));
      data.pdf=btoa(binary);delete data.bytes;
    }
    const result=await request("api/export",{...data,reviewed:true});
    const warnings=result.report.warnings||[];
    message(`Geprüft und gespeichert:\n${result.path}\n${result.report.standard}`+
      (warnings.length?"\nHinweise aus der Prüfung:\n"+warnings.join("\n"):"")+
      (result.report_error?"\n"+result.report_error:"\nPrüfbericht im selben Ordner gespeichert."));
    $("msg").scrollIntoView({block:"nearest"});
  }catch(error){throw new Error("Export nicht gespeichert: "+error.message);}
  finally{exporting=false;$("xml").disabled=false;$("zugferd").disabled=false;}
}

async function refresh(){
  try{
    const info=await request("api/context");
    $("scannerContext").textContent=`${info.pages} Scanseite(n). Exportordner: ${info.save_dir}`;
    $("scanPage").replaceChildren();
    for(let i=0;i<info.pages;i++)$("scanPage").add(new Option(`Seite ${i+1}`,i));
    $("scanImage").hidden=!info.pages;$("readOCR").disabled=!info.pages;
    $("scanText").value="";$("reviewed").checked=false;
    if(info.pages)$("scanImage").src="api/page/0";
  }catch(error){$("scannerContext").textContent="Scanner nicht erreichbar. Öffne E-Rechnung erneut im Scanner. "+error.message;}
}

$("scanPage").onchange=()=>{$("scanImage").src="api/page/"+$("scanPage").value;};
$("refreshScan").onclick=refresh;
$("readOCR").onclick=async()=>{
  $("readOCR").disabled=true;$("scanText").value="OCR läuft. Bitte warten.";
  try{$("scanText").value=(await request("api/ocr",{})).text;}
  catch(error){$("scanText").value="OCR fehlgeschlagen: "+error.message;}
  finally{$("readOCR").disabled=false;}
};
document.addEventListener("input",event=>{
  if(event.target.id!=="reviewed"&&event.target.closest(".form"))$("reviewed").checked=false;
});
document.addEventListener("change",event=>{
  if(event.target.id!=="reviewed"&&event.target.closest(".form"))$("reviewed").checked=false;
});
document.addEventListener("click",event=>{
  if(event.target.id==="add"||event.target.dataset.del!==undefined)$("reviewed").checked=false;
});
refresh();
