import os
import hashlib
import signal
class Utils:
    #获取目录中的文件列表
    def get_file_list(path):
        filelist=[]
        for subfile in os.listdir(path):
            if not '__' in subfile:
                filelist.append(subfile)
        return filelist
        
        
    #获取框架安装路径
    def get_framework_path():
        framework_path=os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
        return framework_path
        
        
    #获取框架的模板路径
    def get_template_path():
        framework_path=Utils.get_framework_path()
        template_path=framework_path+"/widgets/templates/empty_project"
        return template_path
        
    
    #计算字符串的md5值
    def md5(s):
        m = hashlib.md5()
        m.update(s.encode('utf-8'))
        return m.hexdigest()
        
        
    #把日期字符串统一成 YYYYMMDD
    #【2026-12-18】dashboard 与 API 传的是 YYYY-MM-DD，而调用方历史上按 YYYYMMDD 硬切片
    #（s[:4]-s[4:6]-s[6:8]），'2024-01-02' 被切成 '2024'+'-0'+'1-' → '2024--0-1-'，
    #下游 pd.to_datetime 直接抛 Unknown datetime string format。
    #只处理「看起来像日期」的输入（去掉 - / / / 空格后正好 8 位数字），其余原样返回。
    @staticmethod
    def to_compact_date(s):
        if s is None:
            return None
        s = str(s).strip()
        if not s:
            return s
        head = s.split(' ')[0].split('T')[0]
        digits = head.replace('-', '').replace('/', '')
        if not digits.isdigit() or len(digits) < 8:
            return s
        return digits[:8]

    #把日期字符串统一成 YYYY-MM-DD（空值原样返回：空 = 不限区间）
    @staticmethod
    def to_dash_date(s):
        if s is None:
            return ''
        s = str(s).strip()
        if not s:
            return ''
        c = Utils.to_compact_date(s)
        if len(c) != 8 or not c.isdigit():
            return s
        return f"{c[:4]}-{c[4:6]}-{c[6:8]}"

    def write_pids(pid="",module_name="",vendor_name=""):
        import runtime.global_var as global_var
        from runtime.constant import BASE_DIR
        if module_name=="":
            module_name=global_var.module_name
        if vendor_name=="":
            vendor_name=global_var.args.vendor
        if vendor_name==None:
            vendor_name="default"
            
        pids_path1=BASE_DIR+"/data/cache/runtime/"+module_name+".pids"
        with open(pids_path1, "a") as f:
            f.write(str(pid)+"\n")    
            
        pids_path2=BASE_DIR+"/data/cache/runtime/"+module_name+"_"+vendor_name+".pids"
        with open(pids_path2, "a") as f:
            f.write(str(pid)+"\n")  
        
    def auto_exit():
        pgid = os.getpgid(0)
        os.killpg(pgid, signal.SIGTERM)