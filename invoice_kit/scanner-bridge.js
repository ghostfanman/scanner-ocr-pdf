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
    data.draft=(await import("./generator.js")).state();   // Firmenangaben für die nächste Rechnung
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
    $("scanImage").hidden=!info.pages;$("readOCR").disabled=!info.pages;$("prefill").disabled=!info.pages;
    $("scanText").value="";$("reviewed").checked=false;
    if(info.pages)$("scanImage").src="api/page/0";
    prefillKind=info.prefill||"";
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

/* ---------- Übernahme aus dem Scan ---------- */
const COPY_NOTE="Digitale Abschrift einer Papierrechnung, erstellt vom Rechnungsempfänger. Maßgeblich ist das Original des Ausstellers.";
let prefillKind="",previousDraft=null;
function prefillStatus(text,kind=""){$("prefillStatus").textContent=text;$("prefillStatus").className=kind;}
function clearMarks(){document.querySelectorAll(".from-scan").forEach(el=>el.classList.remove("from-scan"));}

async function prefill(){
  const editor=await import("./generator.js");
  $("prefill").disabled=true;prefillStatus("Der Scan wird gelesen. Das dauert je Seite einige Sekunden.");
  try{
    const result=await request("api/prefill",{});
    previousDraft=editor.state();
    // Leer beginnen: Beispieldaten dürfen nie in einer echten Rechnung stehen.
    const draft={taxCase:"S",docType:"380",lang:"de",cur:"EUR",fromCountry:"DE",toCountry:"DE",due:"14",
      num:"",date:"",...result.fields,items:result.items.length?result.items:[{desc:"",qty:1,unit:"C62",price:"",rate:19}]};
    draft.serviceDate=result.fields.serviceDate||result.fields.date||"";
    if(prefillKind!=="own"){draft.note=COPY_NOTE;draft.qrCode=false;}
    editor.load(draft);
    clearMarks();
    for(const key of Object.keys(result.fields))if(result.fields[key])$(key)?.classList.add("from-scan");
    if(result.items.length)document.querySelectorAll("#items input").forEach(el=>el.classList.add("from-scan"));
    $("scanText").value=result.text;$("scanDetails").open=true;$("undoPrefill").hidden=false;
    const errors=editor.check()?0:document.querySelectorAll('[aria-invalid="true"]').length;
    message("");
    prefillStatus([result.note,result.recipient_note,
      result.known.length?`Bekannte Angaben ergänzt: ${result.known.join(", ")}.`:"",
      errors?`${errors} Pflichtangaben fehlen noch, sie sind rot markiert.`:"Alle Pflichtangaben sind ausgefüllt.",
      "Gelb hinterlegte Felder stammen aus dem Scan. Bitte mit dem Original vergleichen."].filter(Boolean).join("\n"),
      result.checked?"good":"warn");
    $("prefillStatus").scrollIntoView({block:"nearest"});
  }catch(error){prefillStatus("Übernahme nicht möglich: "+error.message,"warn");}
  finally{$("prefill").disabled=false;}
}
$("prefill").onclick=prefill;
$("undoPrefill").onclick=async()=>{
  if(previousDraft)(await import("./generator.js")).load(previousDraft);
  previousDraft=null;clearMarks();$("undoPrefill").hidden=true;prefillStatus("Der vorherige Entwurf ist wiederhergestellt.");
};
document.addEventListener("input",event=>event.target.classList?.remove("from-scan"));

document.addEventListener("input",event=>{
  if(event.target.id!=="reviewed"&&event.target.closest(".form"))$("reviewed").checked=false;
});
document.addEventListener("change",event=>{
  if(event.target.id!=="reviewed"&&event.target.closest(".form"))$("reviewed").checked=false;
});
document.addEventListener("click",event=>{
  if(event.target.id==="add"||event.target.dataset.del!==undefined)$("reviewed").checked=false;
});
refresh().then(()=>{if(prefillKind)prefill();});
